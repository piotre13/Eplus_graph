# Proposal: `idfgraph-mcp` — token-efficient IDF access for LLM agents

**Status:** proposal (not implemented)
**Scope:** new `idfgraph/model.py`, `idfgraph/cache.py`, `idfgraph/writer.py`,
`idfgraph/formats.py`, `idfgraph/mcp_server.py`; expanded `idfgraph/idd.py`;
new `pyproject.toml`; a bundled skill + `.mcp.json` template. Existing FastAPI
viewer (`server.py`, `__main__.py`, `web/`) stays intact.

---

## Context — why

An EnergyPlus IDF is huge (examples here run to 8.5 MB ≈ ~2 M tokens). When an
LLM coding agent reads raw IDF text to answer "what feeds this coil", "which
loop is this on", or to edit a field, it burns enormous context on text it must
then re-derive structure from. This repo **already** extracts exactly the
expensive-to-derive structure — object names, reference edges, shared-node
"plumbing" connections, categories, and per-object line ranges — via
`parser.parse_idf` → `graphbuild.build_graph`. Today that structure is only
served to a browser.

**Goal:** expose the same structure to an agent as an **MCP server** so the
agent can read, describe, generate, correct, and modify IDF files at an
order-of-magnitude lower token cost than raw file access — while gaining
IDD-schema *validation* that raw-text editing cannot provide cheaply.

**Outcome:** `uvx idfgraph-mcp` (or `pipx`), registered in Claude Code with
`claude mcp add`, gives any EnergyPlus repo a set of `idf_*` tools. A thin skill
+ `CLAUDE.md` snippet steer the agent to prefer them over raw `Read`.

### Locked design decisions

| Decision | Choice |
|---|---|
| Delivery | MCP server (core) + thin skill / `CLAUDE.md` nudge |
| Scope | Full read **and** write (read, describe, generate, correct, modify) |
| Write path | Server-side write tools: splice by line-range, IDD-validate, re-parse, return diff |
| Model state | Load-by-path + mtime cache (many IDFs per repo) |
| Return format | Compact line-oriented text default; `format="json"` opt-in |
| Validation | **Full schema** — type, min/max, choice-enum, required-field, ref existence |
| Addressing | **Name-first** (`type::name`), numeric index accepted as volatile fallback |
| Transport | stdio (Claude Code local) |

---

## Architecture

One shared, dependency-free core; two entry points (web + MCP) over it.

```
parser / graphbuild / categories / idd     (pure stdlib — unchanged public API)
        │
        ├── model.Model         one loaded IDF + all lookups + query methods
        │      (lifts AppState lookups out of server.py; adds query helpers)
        │
        ├── cache.ModelCache    {path+mtime -> Model}, {version -> IDDInfo}
        ├── writer              splice-by-line-range edits, re-locate by uid
        ├── formats             compact-text / json renderers
        │
        ├── server.py (FastAPI) ── existing browser viewer (unchanged behavior)
        └── mcp_server.py (MCP) ── new: idf_* tools over ModelCache + writer
```

**Key reuse:** `AppState` (`server.py:29-78`) already precomputes `by_index`,
`id_to_index`, `ref_out`, `ref_in`, `obj_groups`, `node_label` with **no
FastAPI coupling** — the request/response objects are only touched in the route
handlers. That logic, plus the per-field/ref/plumbing assembly currently inlined
in `object_detail` (`server.py:200-258`), moves verbatim into `model.Model` so
both entry points share it. `server.py` then keeps a module-level
`STATE = Model()`; MCP keeps a `ModelCache` of many `Model`s.

---

## Phase 1 — Extract the shared `Model` (no behavior change)

**New `idfgraph/model.py`.** A `Model` class = today's `AppState` state +
lookups + query methods. Move, don't rewrite:

- Constructor / `load_text` / `load_path` / `_reset_lookups`: lift from
  `AppState` (`server.py:29-78`). Drop the global-singleton assumption — a
  `Model` is one loaded file; callers hold as many as they like.
- Add a **name index**: `name_to_index: dict[normalized_name -> list[int]]`
  (list, since duplicate names across types are possible) and
  `uid_to_index: dict["type::normname" -> int]`. Built in `load_text` alongside
  the existing lookups, using `parser.normalize_key` (`parser.py:21`).
- **Query methods** (pure, return plain dicts — formatting happens later):
  - `overview()` → counts by category, version, IDD mode, top hubs,
    plumbing-group count. Mirrors `_meta_dict` (`server.py:84-116`).
  - `resolve(ref)` → index, from name / `type::name` / int. Central addressing.
  - `get_object(index)` → the dict currently built by `object_detail`
    (`server.py:200-258`): fields, `references_out`/`references_in` (via the
    existing `ref_list` closure logic), `plumbing`, line range, `raw_text`.
  - `search(query, type, category, limit)` → matching objects (index, type,
    name, category).
  - `list(category, type, limit)`.
  - `trace(index, direction, depth, edge, limit)` → BFS over graph adjacency.
    Build a `dict[obj_id -> list[(neighbor_id, kind, label)]]` from
    `graph.edges` once in `load_text`; `trace` walks it with a depth/node cap.

**Refactor `server.py`** to import `Model` and set `STATE = Model()`; rewrite
the route handlers to call the new query methods (thin JSON wrappers). The web
app's observable behavior is unchanged — this is the regression guard for the
whole phase (compare `/api/meta`, `/api/object/{i}`, `/api/graph` before/after).

---

## Phase 2 — Load-by-path cache

**New `idfgraph/cache.py`.**

- `ModelCache.get(path) -> Model`: `stat().st_mtime`; parse+build on first sight
  or when mtime changed; else return cached `Model`. Keyed by absolute path.
- Global `idd_cache: dict[version -> IDDInfo]` — the 26.1 IDD is 4.5 MB; parse
  once per version, not per file.
- `ensure_idd(major_minor)` — wraps `discover_idd` (`idd.py:27`) +
  `fetch_idd` (Phase 5) so precise/validated mode works for any version, not
  just the one bundled IDD.

The MCP tools call `cache.get(path)` first thing — the agent never issues a
separate "load" call, saving a round-trip.

---

## Phase 3 — Expand the IDD parser for full-schema validation

Today `IDDInfo` (`idd.py:72-81`) captures only `name_field` and `ref_fields`
(indices). Full-schema validation needs per-field detail.

**Extend `idd.py`:**

```python
@dataclass
class FieldSpec:
    index: int
    name: str                     # \field
    ftype: str                    # real | integer | alpha | choice | node | object-list
    minimum: float | None         # \minimum / \minimum>
    maximum: float | None         # \maximum / \maximum<
    min_exclusive: bool
    max_exclusive: bool
    choices: set[str]             # \key values (lowercased)
    required: bool                # \required-field
    is_reference: bool            # \object-list  (this field points at a name)
    is_name: bool                 # \reference    (this field defines a name)
    object_lists: set[str]        # \object-list target list name(s)

@dataclass
class IDDInfo:
    ref_fields: dict[str, set[int]]        # kept (back-comp with build_graph)
    name_field: dict[str, int]             # kept
    fields: dict[str, list[FieldSpec]]     # NEW: type -> ordered field specs
    min_fields: dict[str, int]             # NEW: \min-fields
    reference_lists: dict[str, set[str]]   # NEW: list name -> {types defining it}
```

Extend the `load_idd` state machine (`idd.py:84-154`) to also capture, per
field: `\field`, `\type`, `\minimum[>]`, `\maximum[<]`, `\key` (accumulate),
`\required-field`, `\object-list`; per object: `\min-fields`. The existing
`build_graph` path keeps using `ref_fields`/`name_field` untouched — additive
change only.

**Validation helpers** (in `idd.py` or a small `idfgraph/validate.py`):

- `validate_field(model, otype, pos, value) -> list[str]` — type parse,
  range (respecting exclusivity), choice-enum membership, and for
  `object-list` fields, that the referenced name resolves in `model`.
- `validate_object(model, obj) -> list[str]` — required fields present,
  min-fields count, per-field checks, name uniqueness.
- Graceful degrade: if no IDD (offline, unknown version, fetch failed),
  validators return a single "unvalidated (no IDD)" note and **warn, not block**
  (writes still succeed — mirrors today's heuristic fallback philosophy).

---

## Phase 4 — Write tools (splice by line-range)

**New `idfgraph/writer.py`.** Every write:

1. `cache.get(path)` — re-reads if the file changed under us (mtime).
2. **Re-locate the target by uid** (`type::name`), not a stale line number —
   robust across prior edits and external changes.
3. Build the new block with `IDFObject.to_idf()` (`parser.py:62`).
4. **Splice** the file text between `obj.start_line`/`obj.end_line`
   (`parser.py`) — replace only that block; the rest of the file stays
   byte-identical (small git diff, comments elsewhere preserved).
5. Re-parse + re-build that `Model` (invalidate cache entry).
6. Return a **compact unified diff** of the changed region only.

**Operations:**

- `set_field(path, ref, field, value)` — `field` by name (via `FieldSpec`) or
  index. Validate before write; reject with the issue list on failure.
- `add_object(path, otype, fields: dict)` — validate required/min-fields;
  **append at end of file** so existing indices and line ranges stay valid
  (only the new object gets a new index). Field order/labels come from the IDD
  `FieldSpec` list, so the emitted block is schema-correct.
- `delete_object(path, ref)` — splice the block out.
- `apply_ops(path, ops)` — **batch**: validate all, apply in one pass, re-parse
  once, return one diff. Turns an N-object edit into one round-trip.

All writes are name-addressed, so `delete` renumbering later indices never
corrupts a follow-up op in the same batch.

---

## Phase 5 — Fetch IDD on demand (from the existing proposal)

Implement `fetch_idd` / `ensure_idd` exactly as designed in
`docs/proposal-auto-idd-selection.md` (stdlib `urllib`, cache to
`idd/<version>.idd`, nearest-version fallback, silent offline degrade). This is
what makes full-schema validation available for **any** IDF version, not just
the bundled 26.1. Default the fetch **on** for the MCP server (agents want
precise mode), with `$IDFGRAPH_FETCH_IDD=0` to force offline.

---

## Phase 6 — MCP server + compact formatting

**New `idfgraph/formats.py`** — compact-text renderers (the token lever) with a
`format="json"` bypass. Example `idf_get_object` text form:

```
#42 Coil:Cooling:DX:SingleSpeed "Main Cooling Coil"  [HVAC] lines 812-841
fields: Availability=AlwaysOn; RatedCOP=3.0; RatedAirFlow=autosize; ...
out: ->Curve:Biquadratic#88 "CoolCapFT" (CapFT); ->Schedule:Compact#7 (Availability)
in:  <-CoilSystem:Cooling:DX#41 (Cooling Coil Name)
plumb: "Main Cooling Coil Air Inlet"<->Fan:OnOff#40; "...Air Outlet"<->AirLoopHVAC:...#43
```

**New `idfgraph/mcp_server.py`** — official `mcp` Python SDK (FastMCP), stdio.
Tools (each takes `path`; addressing is name-first):

| Tool | Purpose | Verb |
|---|---|---|
| `idf_overview(path)` | version, IDD mode, counts/category, hubs, loop count | read/describe |
| `idf_search(path, query, type?, category?, limit=50)` | find objects | read |
| `idf_get_object(path, ref, format="text")` | one object + refs in/out + plumbing + line range | read |
| `idf_trace(path, ref, direction="both", depth=2, edge="both", limit=50)` | BFS connectivity ("what's on this loop") | describe |
| `idf_list(path, category?, type?, limit=100)` | enumerate a class | read |
| `idf_object_schema(otype)` | IDD field order, types, ranges, choices, required, ref targets | generate |
| `idf_validate(path, ref?)` | schema issues for one object or whole file | correct |
| `idf_set_field(path, ref, field, value)` | edit one field, validated | correct/modify |
| `idf_add_object(path, otype, fields)` | insert a schema-correct object | generate |
| `idf_delete_object(path, ref)` | remove an object | modify |
| `idf_edit(path, ops=[...])` | batched write, one diff | modify |

`idf_object_schema` + `idf_validate` are what let the agent *generate* and
*correct* cheaply — it asks the schema instead of reading the 4.5 MB IDD, and
asks what's wrong instead of eyeballing raw text.

**Caps** (anti-blowup): `trace` depth 2 / ≤50 nodes; `search`/`list` ≤ limit
with an "N more" note; `get_object` omits `raw_text` unless `format="raw"`.

---

## Phase 7 — Packaging & adoption

**New `pyproject.toml`** (replaces reliance on cwd import):

- Build backend: `hatchling` (or `setuptools`). Package `idfgraph`, include
  `web/` and `idd/` as data.
- Deps: `fastapi>=0.110`, `uvicorn[standard]>=0.29`, `python-multipart>=0.0.9`
  (existing) + `mcp>=1.0`.
- Entry points:
  - `idfgraph = "idfgraph.__main__:main"` (web viewer, unchanged)
  - `idfgraph-mcp = "idfgraph.mcp_server:main"` (new)
- Enables `uvx idfgraph-mcp` / `pipx install` / `pip install -e .`.

**Adoption bundle:**

- `skills/idf-graph/SKILL.md` — short: "For any EnergyPlus `.idf` task, use the
  `idf_*` MCP tools; never raw-`Read` an `.idf`. Read → `idf_get_object` /
  `idf_trace`; generate → `idf_object_schema` then `idf_add_object`; fix →
  `idf_validate` then `idf_set_field`."
- `.mcp.json` template + README snippet for `claude mcp add idf -- uvx
  idfgraph-mcp`, and a `CLAUDE.md` block users drop into their EnergyPlus repo.

---

## Files at a glance

| File | Action |
|---|---|
| `idfgraph/model.py` | **new** — `Model` (lifted `AppState` + query methods) |
| `idfgraph/cache.py` | **new** — `ModelCache`, `idd_cache`, `ensure_idd` |
| `idfgraph/writer.py` | **new** — splice writes, batch, diff |
| `idfgraph/validate.py` | **new** — field/object validators |
| `idfgraph/formats.py` | **new** — compact-text / json renderers |
| `idfgraph/mcp_server.py` | **new** — FastMCP stdio server, `idf_*` tools |
| `idfgraph/idd.py` | **expand** — `FieldSpec`, full-schema capture, `fetch_idd` |
| `idfgraph/server.py` | **refactor** — use `Model`; behavior unchanged |
| `pyproject.toml` | **new** — packaging + `idfgraph-mcp` entry point |
| `skills/idf-graph/SKILL.md`, `.mcp.json` | **new** — adoption bundle |

Core `parser.py` / `graphbuild.py` / `categories.py`: **unchanged** public API.

---

## Verification (end-to-end)

1. **Phase-1 regression:** capture `/api/meta`, `/api/object/{i}`, `/api/graph`
   JSON for `examples/1ZoneDataCenterCRAC_wApproachTemp.idf` before refactor;
   assert byte-identical after. The web app is the guard.
2. **Query parity:** `Model.get_object(i)` dict == old `object_detail(i)` payload
   for every object in a small example.
3. **Round-trip fidelity:** `idf_set_field` on a coil COP → re-read file; assert
   the value changed and **every line outside the spliced block is
   byte-identical** (diff shows only that block).
4. **Validation:** feed a bad `\object-list` ref, an out-of-range numeric, a bad
   `\key` enum, a missing required field → each rejected with a specific issue;
   a valid edit accepted.
5. **Cache:** touch the file externally between two `idf_get_object` calls →
   second call reflects the change (mtime invalidation).
6. **MCP smoke:** `mcp` dev inspector (or a stdio client script) exercises every
   tool against `examples/*.idf`; confirm compact-text and `format="json"` both
   render.
7. **Install:** `pip install -e .`; `idfgraph-mcp` launches on stdio;
   `claude mcp add idf -- idfgraph-mcp` → tools listed in Claude Code.
8. **Token benchmark (headline metric):** pick a real question
   ("what feeds Main Cooling Coil and what's its COP") on the 8.5 MB example;
   compare tokens for raw `Read` + grep vs `idf_overview` + `idf_trace` +
   `idf_get_object`. Record the ratio in the README.

---

## Risks / open points

- **Round-trip reformats the *edited* block.** `to_idf()` normalizes spacing and
  regenerates `!- Label` comments for the object it rewrites; mid-block oddities
  in that one object are not preserved. Splice-by-line-range confines this to the
  edited block only — the rest of the file is untouched. Acceptable per design.
- **Validation quality tracks IDD availability.** No IDD (offline + unknown
  version + fetch off) → writes proceed unvalidated with a warning. `fetch_idd`
  (Phase 5) minimizes this.
- **`mcp` SDK is a new runtime dependency** — but only for the MCP entry point;
  the core and the web viewer stay dependency-light.
- **Concurrent external edits** during a batch are handled by re-read +
  re-locate-by-uid, but a file rewritten wholesale mid-batch will re-parse and
  may fail to locate a uid — reported as a clear error rather than a silent
  clobber.
