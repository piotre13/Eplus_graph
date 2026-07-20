"""Compact-text renderers — the token lever for the MCP tools.

Every idf_* tool defaults to these; format="json" bypasses them and returns
the underlying dict/list straight from Model/validate/writer for callers
that want structure instead of prose. Kept deliberately dumb: no query
logic lives here, only dict-in/string-out formatting, so it's trivial to
keep in sync with whatever Model/validate/writer actually return.
"""

from __future__ import annotations

from typing import Optional


def format_overview(ov: dict) -> str:
    if not ov.get("loaded"):
        return "no model loaded"
    lines = [
        f"{ov['filename']}  v{ov.get('version') or '?'}  "
        f"{ov['object_count']} objects, {ov['node_count']} nodes, {ov['edge_count']} edges",
        "idd: " + ov["idd"]["mode"] + (f" ({ov['idd']['path']})" if ov["idd"]["path"] else ""),
    ]
    if ov.get("categories"):
        cats = ", ".join(f"{c['name']}={c['count']}" for c in ov["categories"])
        lines.append("categories: " + cats)
    if ov.get("suppressed_hubs"):
        hubs = ", ".join(f"{h['value']}({h['degree']})" for h in ov["suppressed_hubs"][:5])
        lines.append(f"suppressed hubs (plumbing groups too large to be real): {hubs}")
    return "\n".join(lines)


def format_object_list(results: list[dict], truncated: bool = False) -> str:
    if not results:
        return "(no matches)"
    lines = [f'#{r["index"]} {r["type"]} "{r["name"]}" [{r["category"]}]' for r in results]
    if truncated:
        lines.append(f"... (truncated at {len(results)}, more may match — narrow the query)")
    return "\n".join(lines)


def fieldspec_to_dict(fs) -> dict:
    return {
        "index": fs.index, "name": fs.name, "type": fs.ftype,
        "minimum": fs.minimum, "maximum": fs.maximum,
        "min_exclusive": fs.min_exclusive, "max_exclusive": fs.max_exclusive,
        "choices": sorted(fs.choices), "required": fs.required,
        "is_reference": fs.is_reference, "is_name": fs.is_name,
        "object_lists": sorted(fs.object_lists),
    }


def format_object(detail: dict, include_raw: bool = False) -> str:
    lines = [
        f'#{detail["index"]} {detail["type"]} "{detail["name"]}"  '
        f'[{detail["category"]}] lines {detail["start_line"]}-{detail["end_line"]}'
    ]
    filled = [f for f in detail["fields"] if f["value"].strip()]
    if filled:
        lines.append("fields: " + "; ".join(f'{f["label"]}={f["value"]}' for f in filled))
    if detail["references_out"]:
        parts = [f'->{r["type"]}#{r["index"]} "{r["label"]}" ({r["via"]})'
                for r in detail["references_out"]]
        lines.append("out: " + "; ".join(parts))
    if detail["references_in"]:
        parts = [f'<-{r["type"]}#{r["index"]} ({r["via"]})' for r in detail["references_in"]]
        lines.append("in:  " + "; ".join(parts))
    if detail["plumbing"]:
        parts = []
        for p in detail["plumbing"]:
            neigh = ", ".join(f'{n["type"]}#{n["index"]}' for n in p["neighbors"])
            parts.append(f'"{p["name"]}"<->{neigh}')
        lines.append("plumb: " + "; ".join(parts))
    if include_raw:
        lines.append("raw:\n" + detail["raw_text"])
    return "\n".join(lines)


def format_trace(result: dict) -> str:
    root = result.get("root")
    if root is None:
        return "(object not found)"
    lines = [f'root: #{root["index"]} {root["type"]} "{root["name"]}"']
    for n in result["nodes"]:
        arrow = "~~" if n["kind"] == "node" else "->"
        via = f' via "{n["label"]}"' if n.get("label") else ""
        lines.append(f'  d{n["depth"]} {arrow} #{n["index"]} {n["type"]} "{n["name"]}"{via}')
    if not result["nodes"]:
        lines.append("  (no connections found within depth/limit)")
    return "\n".join(lines)


def format_schema(otype: str, specs: Optional[list], min_fields: Optional[int]) -> str:
    if not specs:
        return f"{otype}: not in schema (no IDD loaded for this file, or unknown type)"
    lines = [f"{otype}  ({len(specs)} fields, min-fields={min_fields or 0})"]
    for fs in specs:
        bits = [fs.ftype or "?"]
        if fs.required:
            bits.append("required")
        if fs.minimum is not None:
            bits.append(f"min{'>' if fs.min_exclusive else '>='}{fs.minimum}")
        if fs.maximum is not None:
            bits.append(f"max{'<' if fs.max_exclusive else '<='}{fs.maximum}")
        if fs.choices:
            bits.append("choices=" + "|".join(sorted(fs.choices)))
        if fs.object_lists:
            bits.append("refs=" + ",".join(sorted(fs.object_lists)))
        lines.append(f"  {fs.index + 1}. {fs.name}  [{', '.join(bits)}]")
    return "\n".join(lines)


def format_issues(issues: list[str], label: str = "") -> str:
    prefix = f"{label}: " if label else ""
    if not issues:
        return prefix + "OK"
    return prefix + "\n".join(f"- {i}" for i in issues)


def format_bulk_validation(results: list[dict], truncated: bool, limit: int) -> str:
    if not results:
        return "no validation issues found (schema-known objects only)"
    lines = [f'#{r["index"]} {r["type"]} "{r["name"]}": ' + "; ".join(r["issues"])
            for r in results]
    if truncated:
        lines.append(f"... (truncated at {limit} objects with issues)")
    return "\n".join(lines)


def format_write_result(res) -> str:
    lines = [f"wrote {res.path}", f"touched: {res.indices}"]
    if res.warnings:
        lines.append("warnings:")
        lines.extend(f"  - {w}" for w in res.warnings)
    if res.diff:
        lines.append(res.diff)
    return "\n".join(lines)


def format_write_error(exc) -> str:
    if getattr(exc, "issues", None):
        return str(exc) + "\n" + "\n".join(f"- {i}" for i in exc.issues)
    return str(exc)
