"""Splice-by-line-range write tools: set_field, add_object, delete_object,
and the batch form apply_ops that all three are built on.

Design (see docs/proposal-idf-mcp.md, Phase 4):

1. `cache.get(path)` — re-reads the file if it changed under us (mtime).
2. Every ref is re-located by uid (`type::name`), never a remembered line
   number — robust across prior edits and any external changes.
3. Each op updates a local, disposable copy of the object/name indices
   (`objects_by_index` etc.) so later ops in the same batch can resolve
   refs to objects a prior op in the batch edited, renamed, or created —
   without touching the shared cached Model or re-parsing mid-batch.
4. After all ops are staged, each *originally on-disk* object that was
   edited/deleted contributes exactly one line-range splice (keyed by
   index, so N edits to the same object collapse into one — never a
   stale/duplicate range). Splices apply bottom-to-top by line number, so
   a range computed for one op is never invalidated by another op
   growing/shrinking a block above it. New objects are appended once, at
   the very end, which never shifts any other line number either way.
5. One write, one re-parse, and a compact unified diff — one hunk per
   touched/added object, not a whole-file diff. Every untouched line of
   the file stays byte-identical.

Validation is warn-not-block for anything the schema can't speak to (no
IDD, unknown type, ...) and block for anything it can (bad range, bad enum,
dangling object-list ref, missing required field) — see validate.py.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field as dc_field
from typing import Optional, Union

from .cache import ModelCache
from .model import Model
from .parser import IDFField, IDFObject, normalize_key
from .validate import validate_field, validate_object

Ref = Union[str, int]


class WriteError(Exception):
    """A write was rejected: bad ref/field, or blocking validation issues."""

    def __init__(self, message: str, issues: Optional[list[str]] = None):
        super().__init__(message)
        self.issues = issues or []


@dataclass
class WriteResult:
    path: str
    diff: str
    indices: list[int] = dc_field(default_factory=list)   # touched/created, in op order
    warnings: list[str] = dc_field(default_factory=list)


def _blocking(issues: list[str]) -> list[str]:
    """'unvalidated (...)' notes are advisory (warn), everything else blocks."""
    return [i for i in issues if not i.startswith("unvalidated")]


def _advisory(issues: list[str]) -> list[str]:
    return [i for i in issues if i.startswith("unvalidated")]


def _field_position(model: Model, obj: IDFObject, field: Union[str, int]) -> int:
    """Resolve a field name/0-based-position to an index in obj.fields."""
    if isinstance(field, int):
        return field
    s = str(field).strip()
    if s.lstrip("-").isdigit():
        return int(s)
    key = normalize_key(s)
    if model.idd and model.idd.loaded:
        specs = model.idd.fields.get(obj.obj_type.strip().lower())
        if specs:
            for fs in specs:
                if normalize_key(fs.name) == key:
                    return fs.index
    for i, f in enumerate(obj.fields):
        if f.label and normalize_key(f.label) == key:
            return i
    raise WriteError(f"unknown field {field!r} for {obj.obj_type}")


def _with_field_value(obj: IDFObject, pos: int, value: str) -> IDFObject:
    fields = list(obj.fields)
    while len(fields) <= pos:
        fields.append(IDFField(value=""))
    old = fields[pos]
    fields[pos] = IDFField(value=value, label=old.label)
    return IDFObject(index=obj.index, obj_type=obj.obj_type, fields=fields,
                     start_line=obj.start_line, end_line=obj.end_line)


def _build_new_object(model: Model, otype: str, fields: dict, index: int) -> IDFObject:
    """Order/label a new object's fields from the IDD schema when known;
    otherwise take `fields` in the order given (best-effort, heuristic)."""
    specs = (model.idd.fields.get(otype.strip().lower())
            if model.idd and model.idd.loaded else None)
    if specs:
        by_name = {normalize_key(str(k)): v for k, v in fields.items()}
        out = []
        for fs in specs:
            v = by_name.get(normalize_key(fs.name))
            if v is None:
                v = fields.get(str(fs.index))
            if v is None:
                v = fields.get(str(fs.index + 1))
            out.append(IDFField(value=("" if v is None else str(v)), label=fs.name))
    else:
        out = [IDFField(value=str(v), label=str(k)) for k, v in fields.items()]
    return IDFObject(index=index, obj_type=otype, fields=out, start_line=0, end_line=0)


def _split_lines(text: str) -> list[str]:
    lines = text.split("\n")
    if text.endswith("\n"):
        lines = lines[:-1]
    return lines


def _block_lines(block_text: str) -> list[str]:
    lines = block_text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    return lines


def apply_ops(cache: ModelCache, path: str, ops: list[dict],
             validate: bool = True) -> WriteResult:
    """Apply a batch of {"op": "set_field"|"add_object"|"delete_object", ...}
    dicts in one round-trip: one write, one re-parse, one diff.

    set_field: {"op": "set_field", "ref": ..., "field": ..., "value": ...}
    add_object: {"op": "add_object", "otype": ..., "fields": {...}}
    delete_object: {"op": "delete_object", "ref": ...}
    """
    model = cache.get(path)
    orig_lines = _split_lines(model.text)
    original_count = len(model.objects)

    # Disposable local copies of the addressing indices: ops earlier in this
    # batch (an added object, a rename) must be resolvable by later ops
    # without mutating the shared cached Model or re-parsing mid-batch.
    name_to_index = {k: list(v) for k, v in model.name_to_index.items()}
    uid_to_index = dict(model.uid_to_index)
    objects_by_index: dict[int, IDFObject] = dict(model.by_index)
    next_index = original_count

    edited_real: set[int] = set()      # on-disk objects with a pending field edit
    deleted_real: set[int] = set()     # on-disk objects pending deletion
    added_order: list[int] = []        # indices >= original_count, pending append

    warnings: list[str] = []
    touched: list[int] = []

    def resolve(ref: Ref) -> int:
        if isinstance(ref, int):
            if ref in objects_by_index:
                return ref
            raise WriteError(f"no object at index {ref}")
        s = str(ref).strip()
        if s.lstrip("-").isdigit() and int(s) in objects_by_index:
            return int(s)
        if "::" in s:
            otype, _, name = s.partition("::")
            uid = f"{otype.strip().lower()}::{normalize_key(name)}"
            if uid in uid_to_index:
                return uid_to_index[uid]
            raise WriteError(f"no object matches {ref!r}")
        matches = name_to_index.get(normalize_key(s))
        if not matches:
            raise WriteError(f"no object named {ref!r}")
        if len(matches) > 1:
            raise WriteError(
                f"{ref!r} is ambiguous ({len(matches)} matches) — use 'type::name'")
        return matches[0]

    def reindex_name(old_obj: IDFObject, new_obj: IDFObject, idx: int) -> None:
        old_key = normalize_key(old_obj.display_label)
        uid_to_index.pop(f"{old_obj.obj_type.strip().lower()}::{old_key}", None)
        if old_key in name_to_index:
            name_to_index[old_key] = [i for i in name_to_index[old_key] if i != idx]
        new_key = normalize_key(new_obj.display_label)
        uid_to_index[f"{new_obj.obj_type.strip().lower()}::{new_key}"] = idx
        name_to_index.setdefault(new_key, []).append(idx)

    for op in ops:
        kind = op.get("op")

        if kind == "set_field":
            idx = resolve(op["ref"])
            obj = objects_by_index[idx]
            pos = _field_position(model, obj, op["field"])
            value = str(op["value"])
            if validate:
                issues = validate_field(model, obj.obj_type, pos, value)
                blocking = _blocking(issues)
                if blocking:
                    raise WriteError(f"validation failed for {op['ref']!r}", blocking)
                warnings.extend(_advisory(issues))
            new_obj = _with_field_value(obj, pos, value)
            name_idx = (model.idd.name_field.get(obj.obj_type.strip().lower())
                       if model.idd and model.idd.loaded else 0)
            if pos == name_idx:
                reindex_name(obj, new_obj, idx)
            objects_by_index[idx] = new_obj
            if idx < original_count:
                edited_real.add(idx)
            touched.append(idx)

        elif kind == "delete_object":
            idx = resolve(op["ref"])
            obj = objects_by_index[idx]
            if idx < original_count:
                referencers = model.ref_in.get(obj.id, [])
                if referencers:
                    rtypes = sorted({rid.split("#")[0] for rid, _ in referencers})
                    warnings.append(
                        f"deleted {obj.obj_type}::{obj.display_label} while still "
                        f"referenced by {len(referencers)} object(s): {', '.join(rtypes)}")
                deleted_real.add(idx)
                edited_real.discard(idx)
            elif idx in added_order:
                added_order.remove(idx)
            uid = f"{obj.obj_type.strip().lower()}::{normalize_key(obj.display_label)}"
            uid_to_index.pop(uid, None)
            key = normalize_key(obj.display_label)
            if key in name_to_index:
                name_to_index[key] = [i for i in name_to_index[key] if i != idx]
            del objects_by_index[idx]
            touched.append(idx)

        elif kind == "add_object":
            otype = op["otype"]
            new_obj = _build_new_object(model, otype, op["fields"], next_index)
            uid = f"{otype.strip().lower()}::{normalize_key(new_obj.display_label)}"
            if uid in uid_to_index:
                raise WriteError(
                    f"an object {otype}::{new_obj.display_label} already exists")
            if validate:
                issues = validate_object(model, new_obj)
                blocking = _blocking(issues)
                if blocking:
                    raise WriteError(f"validation failed for new {otype}", blocking)
                warnings.extend(_advisory(issues))
            objects_by_index[next_index] = new_obj
            added_order.append(next_index)
            uid_to_index[uid] = next_index
            name_to_index.setdefault(normalize_key(new_obj.display_label), []).append(next_index)
            touched.append(next_index)
            next_index += 1

        else:
            raise WriteError(f"unknown op {kind!r}")

    # ---- build diffs + splice plan from final per-index state -------------
    diffs: list[str] = []

    for idx in sorted(edited_real):
        obj0 = model.by_index[idx]
        old_block = orig_lines[obj0.start_line - 1:obj0.end_line]
        new_block = _block_lines(objects_by_index[idx].to_idf())
        label = f"{path}:{obj0.start_line}-{obj0.end_line}"
        d = "\n".join(difflib.unified_diff(old_block, new_block,
                                           fromfile=label, tofile=label, lineterm=""))
        if d:
            diffs.append(d)

    for idx in sorted(deleted_real):
        obj0 = model.by_index[idx]
        old_block = orig_lines[obj0.start_line - 1:obj0.end_line]
        label = f"{path}:{obj0.start_line}-{obj0.end_line}"
        d = "\n".join(difflib.unified_diff(old_block, [],
                                           fromfile=label, tofile=label, lineterm=""))
        if d:
            diffs.append(d)

    for idx in added_order:
        new_obj = objects_by_index[idx]
        label = f"{path}:+{new_obj.obj_type}::{new_obj.display_label}"
        d = "\n".join(difflib.unified_diff([], _block_lines(new_obj.to_idf()),
                                           fromfile=f"{path}:+new", tofile=label, lineterm=""))
        diffs.append(d)

    range_edits: list[tuple[int, int, list[str]]] = []
    for idx in edited_real:
        obj0 = model.by_index[idx]
        range_edits.append((obj0.start_line, obj0.end_line,
                           _block_lines(objects_by_index[idx].to_idf())))
    for idx in deleted_real:
        obj0 = model.by_index[idx]
        range_edits.append((obj0.start_line, obj0.end_line, []))

    lines = list(orig_lines)
    for start_line, end_line, new_block in sorted(range_edits, key=lambda e: -e[0]):
        lines[start_line - 1:end_line] = new_block
    out = "\n".join(lines) + "\n"

    if added_order:
        blocks = [objects_by_index[idx].to_idf().rstrip("\n") for idx in added_order]
        out = out.rstrip("\n") + "\n\n" + "\n\n".join(blocks) + "\n"

    with open(model.path, "w") as fh:
        fh.write(out)

    cache.invalidate(path)
    cache.get(path)  # re-parse now so the next call sees fresh state

    return WriteResult(path=path, diff="\n\n".join(diffs),
                       indices=list(dict.fromkeys(touched)), warnings=warnings)


def set_field(cache: ModelCache, path: str, ref: Ref, field: Union[str, int],
             value: str, validate: bool = True) -> WriteResult:
    return apply_ops(cache, path,
                     [{"op": "set_field", "ref": ref, "field": field, "value": value}],
                     validate=validate)


def add_object(cache: ModelCache, path: str, otype: str, fields: dict,
               validate: bool = True) -> WriteResult:
    return apply_ops(cache, path,
                     [{"op": "add_object", "otype": otype, "fields": fields}],
                     validate=validate)


def delete_object(cache: ModelCache, path: str, ref: Ref,
                  validate: bool = True) -> WriteResult:
    return apply_ops(cache, path, [{"op": "delete_object", "ref": ref}], validate=validate)
