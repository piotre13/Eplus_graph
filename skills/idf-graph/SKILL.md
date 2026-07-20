---
name: idf-graph
description: Read, describe, generate, correct, and modify EnergyPlus IDF files via the idf_* MCP tools instead of raw file access. Use for any task touching a .idf file — tracing HVAC/plant connectivity, inspecting an object, adding/editing/deleting objects, or checking a value against the EnergyPlus schema.
---

# IDF Graph

For any EnergyPlus `.idf` task, use the `idf_*` MCP tools — never raw-`Read`
an `.idf`. A real IDF runs to millions of tokens; the tools serve the same
structure (objects, references, HVAC/plant plumbing, schema) pre-extracted,
at an order of magnitude lower cost.

Addressing is name-first: `"ObjectType::Object Name"` (or a bare unique
name). A numeric `#index` is a volatile fallback — it shifts after any
add/delete, so don't remember it across calls.

## Workflow

- **Orient first**: `idf_overview(path)` — version, IDD mode, counts,
  suppressed hubs. Always the first call on a file you haven't touched yet.
- **Read** → `idf_search` / `idf_list` to find an object, then
  `idf_get_object` for its fields/refs/plumbing, or `idf_trace` for "what's
  on this loop / what feeds this" connectivity.
- **Generate** → `idf_object_schema(otype)` first (field order, types,
  ranges, choices, required-ness, ref targets), then `idf_add_object` with
  a `fields` dict keyed by those field names.
- **Fix** → `idf_validate(path, ref)` to see what's wrong, then
  `idf_set_field` to correct it. Every write is schema-validated by
  default and rejected with the specific issue list on failure — nothing
  gets written half-valid.
- **Multi-field / multi-object edit** → `idf_edit` with a batch of ops
  (one round-trip, one diff) instead of repeated single calls.

All writes splice only the touched object's line range — the rest of the
file stays byte-identical, so diffs stay small and reviewable.
