"""Full-schema IDD validation: field-level and object-level checks.

Built on the FieldSpec metadata `idd.load_idd` now captures (type, range,
choice-enum, required, object-list target). Graceful degrade is the rule
throughout: an object type or field position outside the schema's knowledge
produces a single "unvalidated" note rather than an error — writes still
succeed (mirrors the existing heuristic-fallback philosophy for missing
IDDs). Callers decide whether to surface these as warnings or block on them;
this module only classifies.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from .idd import IDDInfo, FieldSpec
from .parser import IDFObject, normalize_key, _is_number

if TYPE_CHECKING:
    from .model import Model

_AUTO_KEYWORDS = {"autosize", "autocalculate"}


def _resolves_reference(model: "Model", idd: IDDInfo,
                        object_lists: set[str], value: str) -> bool:
    """Does `value` name an object — or, for a class-name list like
    validBranchEquipmentTypes, an object *type* keyword — that belongs to
    one of `object_lists`?"""
    key = normalize_key(value)

    # Class-name lists (\reference-class-name): valid values are object TYPE
    # keywords (e.g. Branch's "Component Object Type" -> "Fan:VariableVolume"),
    # not instance names — check separately from the instance-name path below.
    for list_name in object_lists:
        if key in idd.class_reference_lists.get(list_name, set()):
            return True

    candidate_types: set[str] = set()
    for list_name in object_lists:
        candidate_types |= idd.reference_lists.get(list_name, set())
    if candidate_types:
        return any(f"{t}::{key}" in model.uid_to_index for t in candidate_types)
    known_lists = any(ln in idd.class_reference_lists for ln in object_lists)
    if known_lists:
        return False
    # We don't know which types declare this list (partial IDD coverage) —
    # fall back to the model's global name registry rather than reject.
    return bool(model.name_to_index.get(key))


def validate_field(model: "Model", otype: str, pos: int, value: str) -> list[str]:
    """Check one field value against its FieldSpec. Empty list = OK."""
    idd = model.idd
    if not idd or not idd.loaded:
        return ["unvalidated (no IDD)"]
    specs = idd.fields.get(otype.strip().lower())
    if specs is None:
        return ["unvalidated (type not in schema)"]
    if pos < 0 or pos >= len(specs):
        return ["unvalidated (field position beyond schema — extensible field?)"]
    return _check_field(model, idd, specs[pos], value)


def _check_field(model: "Model", idd: IDDInfo, fs: FieldSpec, value: str) -> list[str]:
    issues: list[str] = []
    v = value.strip()

    if not v:
        if fs.required:
            issues.append(f"field '{fs.name}' is required but blank")
        return issues

    is_auto = v.lower() in _AUTO_KEYWORDS

    if fs.ftype in ("real", "integer") and not is_auto:
        if not _is_number(v):
            issues.append(f"field '{fs.name}' expects a {fs.ftype}, got '{v}'")
        else:
            num = float(v)
            if fs.ftype == "integer" and not float(num).is_integer():
                issues.append(f"field '{fs.name}' expects an integer, got '{v}'")
            if fs.minimum is not None:
                bad = num <= fs.minimum if fs.min_exclusive else num < fs.minimum
                if bad:
                    op = ">" if fs.min_exclusive else ">="
                    issues.append(
                        f"field '{fs.name}' value {v} violates minimum ({op} {fs.minimum})")
            if fs.maximum is not None:
                bad = num >= fs.maximum if fs.max_exclusive else num > fs.maximum
                if bad:
                    op = "<" if fs.max_exclusive else "<="
                    issues.append(
                        f"field '{fs.name}' value {v} violates maximum ({op} {fs.maximum})")

    if fs.ftype == "choice" and fs.choices and normalize_key(v) not in fs.choices:
        issues.append(
            f"field '{fs.name}' value '{v}' is not a valid choice "
            f"(expected one of: {', '.join(sorted(fs.choices))})")

    if fs.is_reference and not is_auto and not _is_number(v):
        if not _resolves_reference(model, idd, fs.object_lists, v):
            lists = ", ".join(sorted(fs.object_lists)) or "?"
            issues.append(
                f"field '{fs.name}' value '{v}' does not resolve to any "
                f"object in reference list(s) {lists}")

    return issues


def validate_object(model: "Model", obj: IDFObject) -> list[str]:
    """Check one parsed object: required fields, min-fields, per-field, name."""
    idd = model.idd
    if not idd or not idd.loaded:
        return ["unvalidated (no IDD)"]
    otype = obj.obj_type.strip().lower()
    specs = idd.fields.get(otype)
    if specs is None:
        return ["unvalidated (type not in schema)"]

    issues: list[str] = []

    min_fields = idd.min_fields.get(otype, 0)
    if len(obj.fields) < min_fields:
        issues.append(
            f"only {len(obj.fields)} fields present, min-fields is {min_fields}")

    for fs in specs:
        if fs.required:
            v = obj.fields[fs.index].value.strip() if fs.index < len(obj.fields) else ""
            if not v:
                issues.append(f"required field '{fs.name}' (position {fs.index + 1}) is missing")

    for pos, f in enumerate(obj.fields):
        if pos >= len(specs):
            break  # extensible tail fields — not schema-checked here
        issues.extend(_check_field(model, idd, specs[pos], f.value))

    name_idx = idd.name_field.get(otype)
    if name_idx is not None and name_idx < len(obj.fields):
        name = obj.fields[name_idx].value.strip()
        if name:
            # model.name_to_index is keyed by display_label (first field),
            # which is confirmed to equal the IDD name field for every
            # object type in the bundled schema (name_field == 0 for all
            # 533 types) — O(1) avg lookup instead of scanning every object.
            key = normalize_key(name)
            candidates = model.name_to_index.get(key, [])
            dupes = [i for i in candidates
                    if i != obj.index and model.by_index[i].obj_type.strip().lower() == otype]
            if dupes:
                issues.append(
                    f"duplicate name '{name}' shared with {len(dupes)} other "
                    f"{obj.obj_type} object(s)")

    return issues
