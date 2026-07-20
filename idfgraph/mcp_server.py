"""idfgraph-mcp: MCP server exposing idf_* tools over ModelCache + writer.

stdio transport (Claude Code local). One process, many IDF files: each tool
takes `path` and the shared ModelCache loads/re-parses on demand (mtime-
invalidated), so an agent can work across a whole EnergyPlus repo without a
separate "load" call.

Addressing is name-first (`Type::Name`, or a bare unique name); a numeric
#index is accepted as a volatile fallback — it shifts after any add/delete,
so prefer the name form for anything that outlives one call.

Compact text is the default return format (the whole point: read/describe/
generate/correct/modify an IDF at a fraction of raw-file token cost).
format="json" opts into the underlying structured dict/list instead.
"""

from __future__ import annotations

from typing import Literal, Optional, Union

from mcp.server.fastmcp import FastMCP

from . import formats
from .cache import ModelCache
from .idd import PROJECT_IDD_DIR, IDDInfo, load_idd
from .model import Model
from .parser import normalize_key
from .validate import validate_object
from .writer import (WriteError, add_object as _add_object, apply_ops as _apply_ops,
                     delete_object as _delete_object, set_field as _set_field)

mcp = FastMCP(
    "idfgraph",
    instructions=(
        "Tools for reading, describing, generating, correcting, and modifying "
        "EnergyPlus IDF files without reading the raw file. Prefer idf_overview "
        "+ idf_search / idf_trace / idf_get_object over raw file reads for any "
        ".idf task. Addressing is name-first: 'ObjectType::Object Name' (or a "
        "bare unique name); numeric #index is a volatile fallback that shifts "
        "after writes — don't remember it across calls. Before idf_add_object, "
        "call idf_object_schema(otype) for field order and requirements. Every "
        "write is schema-validated by default and rejected with the specific "
        "issue list on failure; nothing is written half-valid."
    ),
)

_cache = ModelCache()

Format = Literal["text", "json"]
GetObjectFormat = Literal["text", "raw", "json"]

_TRACE_MAX_DEPTH = 5
_TRACE_MAX_LIMIT = 200
_LIST_MAX_LIMIT = 500
_VALIDATE_MAX_LIMIT = 500


def _resolve_or_hint(model: Model, ref: str) -> tuple[Optional[int], str]:
    """Resolve `ref`; on failure, say whether it's unknown or ambiguous."""
    idx = model.resolve(ref)
    if idx is not None:
        return idx, ""
    matches = model.name_to_index.get(normalize_key(ref))
    if matches and len(matches) > 1:
        types = sorted({model.by_index[i].obj_type for i in matches})
        return None, (f"{ref!r} is ambiguous ({len(matches)} matches across "
                      f"{', '.join(types)}) — use 'Type::Name'")
    return None, f"no object matches ref={ref!r} — try idf_search(path, query={ref!r})"


def _any_idd() -> Optional[IDDInfo]:
    """Best-effort IDD for idf_object_schema when no `path` is given: reuse
    whatever's already cached in this session, else any bundled IDD on disk."""
    if _cache.idd_cache:
        return next(iter(_cache.idd_cache.values()))
    if not PROJECT_IDD_DIR.is_dir():
        return None
    hits = sorted(PROJECT_IDD_DIR.glob("*.idd"))
    if not hits:
        return None
    info = load_idd(str(hits[0]))
    _cache.idd_cache[str(hits[0])] = info
    return info


@mcp.tool()
def idf_overview(path: str, format: Format = "text") -> Union[str, dict]:
    """Version, IDD mode, object/edge counts by category, suppressed hubs.
    Always the first call for a new file — orients before any search/trace."""
    model = _cache.get(path)
    ov = model.overview()
    return ov if format == "json" else formats.format_overview(ov)


@mcp.tool()
def idf_search(path: str, query: str = "", type: Optional[str] = None,
               category: Optional[str] = None, limit: int = 50,
               format: Format = "text") -> Union[str, dict]:
    """Find objects by name/type substring, filtered by exact type and/or category."""
    model = _cache.get(path)
    limit = max(1, min(limit, _LIST_MAX_LIMIT))
    results = model.search(query=query, type=type, category=category, limit=limit + 1)
    truncated = len(results) > limit
    results = results[:limit]
    if format == "json":
        return {"results": results, "truncated": truncated}
    return formats.format_object_list(results, truncated=truncated)


@mcp.tool()
def idf_list(path: str, category: Optional[str] = None, type: Optional[str] = None,
            limit: int = 100, format: Format = "text") -> Union[str, dict]:
    """Enumerate objects of a category and/or type (no query — use idf_search for that)."""
    model = _cache.get(path)
    limit = max(1, min(limit, _LIST_MAX_LIMIT))
    results = model.list(category=category, type=type, limit=limit + 1)
    truncated = len(results) > limit
    results = results[:limit]
    if format == "json":
        return {"results": results, "truncated": truncated}
    return formats.format_object_list(results, truncated=truncated)


@mcp.tool()
def idf_get_object(path: str, ref: str, format: GetObjectFormat = "text") -> Union[str, dict]:
    """One object: filled fields, references in/out, plumbing, line range.
    format='raw' also includes the original IDF text block; 'json' returns the raw dict."""
    model = _cache.get(path)
    idx, hint = _resolve_or_hint(model, ref)
    if idx is None:
        return hint
    detail = model.get_object(idx)
    if format == "json":
        return detail
    return formats.format_object(detail, include_raw=(format == "raw"))


@mcp.tool()
def idf_trace(path: str, ref: str, direction: Literal["both", "in", "out"] = "both",
             depth: int = 2, edge: Literal["both", "ref", "node"] = "both",
             limit: int = 50, format: Format = "text") -> Union[str, dict]:
    """BFS connectivity from one object — "what's on this loop / what feeds this".
    `edge`: 'ref' (named references only), 'node' (shared system-node plumbing
    only), or 'both'. Depth/limit are hard-capped to keep this cheap."""
    model = _cache.get(path)
    idx, hint = _resolve_or_hint(model, ref)
    if idx is None:
        return hint
    depth = max(1, min(depth, _TRACE_MAX_DEPTH))
    limit = max(1, min(limit, _TRACE_MAX_LIMIT))
    result = model.trace(idx, direction=direction, depth=depth, edge=edge, limit=limit)
    return result if format == "json" else formats.format_trace(result)


@mcp.tool()
def idf_object_schema(otype: str, path: Optional[str] = None,
                      format: Format = "text") -> Union[str, dict]:
    """IDD field order, types, ranges, choices, required-ness, and object-list
    (ref) targets for one object type — call before idf_add_object. Uses the
    IDD of `path` if given, else any IDD already loaded this session or
    bundled locally."""
    idd = _cache.get(path).idd if path else _any_idd()
    key = otype.strip().lower()
    specs = idd.fields.get(key) if idd and idd.loaded else None
    min_fields = idd.min_fields.get(key) if idd and idd.loaded else None
    if format == "json":
        return {"otype": otype, "min_fields": min_fields,
                "fields": [formats.fieldspec_to_dict(fs) for fs in (specs or [])]}
    return formats.format_schema(otype, specs, min_fields)


@mcp.tool()
def idf_validate(path: str, ref: Optional[str] = None, limit: int = 50,
                 format: Format = "text") -> Union[str, dict]:
    """Schema validation: one object (`ref` given) or every schema-known object
    in the file (`ref` omitted). Missing-IDD / unknown-type objects are noted,
    not flagged — only issues the schema can actually speak to are reported."""
    model = _cache.get(path)
    if ref is not None:
        idx, hint = _resolve_or_hint(model, ref)
        if idx is None:
            return hint
        obj = model.by_index[idx]
        issues = validate_object(model, obj)
        if format == "json":
            return {"index": idx, "type": obj.obj_type, "name": obj.display_label,
                    "issues": issues}
        return formats.format_issues(
            issues, label=f'#{idx} {obj.obj_type} "{obj.display_label}"')

    limit = max(1, min(limit, _VALIDATE_MAX_LIMIT))
    flagged = []
    for o in model.objects:
        blocking = [i for i in validate_object(model, o) if not i.startswith("unvalidated")]
        if blocking:
            flagged.append({"index": o.index, "type": o.obj_type,
                            "name": o.display_label, "issues": blocking})
    truncated = len(flagged) > limit
    flagged = flagged[:limit]
    if format == "json":
        return {"flagged": flagged, "truncated": truncated,
                "objects_checked": len(model.objects)}
    return formats.format_bulk_validation(flagged, truncated, limit)


@mcp.tool()
def idf_set_field(path: str, ref: str, field: str, value: str,
                  validate: bool = True) -> str:
    """Edit one field on one object, schema-validated by default (rejected with
    the specific issue list on failure — nothing is written half-valid).
    `field` is a schema field name (e.g. "Rated Air Flow Rate") or a 1-based
    position as a string. Returns a compact diff of just the touched block."""
    try:
        res = _set_field(_cache, path, ref, field, value, validate=validate)
    except WriteError as e:
        return "REJECTED: " + formats.format_write_error(e)
    return formats.format_write_result(res)


@mcp.tool()
def idf_add_object(path: str, otype: str, fields: dict[str, str],
                   validate: bool = True) -> str:
    """Insert a new object, appended at end of file (existing indices/line
    ranges stay valid). `fields` keys match idf_object_schema field names
    (case-insensitive) or a 1-based position as a string; call
    idf_object_schema(otype) first to see what's required."""
    try:
        res = _add_object(_cache, path, otype, fields, validate=validate)
    except WriteError as e:
        return "REJECTED: " + formats.format_write_error(e)
    return formats.format_write_result(res)


@mcp.tool()
def idf_delete_object(path: str, ref: str, validate: bool = True) -> str:
    """Remove an object. Warns (does not block) if other objects still
    reference it by name — check the warning before assuming it's safe."""
    try:
        res = _delete_object(_cache, path, ref, validate=validate)
    except WriteError as e:
        return "REJECTED: " + formats.format_write_error(e)
    return formats.format_write_result(res)


@mcp.tool()
def idf_edit(path: str, ops: list[dict], validate: bool = True) -> str:
    """Batched write — many set_field/add_object/delete_object ops in one
    round-trip: validated together, applied together, one diff. Prefer this
    over repeated idf_set_field calls when editing more than one field/object.

    Each op is one of:
      {"op": "set_field", "ref": ..., "field": ..., "value": ...}
      {"op": "add_object", "otype": ..., "fields": {...}}
      {"op": "delete_object", "ref": ...}
    An object added earlier in the same batch can be referenced (by its new
    name) or further edited by a later op in that same batch."""
    try:
        res = _apply_ops(_cache, path, ops, validate=validate)
    except WriteError as e:
        return "REJECTED: " + formats.format_write_error(e)
    return formats.format_write_result(res)


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
