# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Two front ends over one shared **EnergyPlus IDF** parser: an interactive web viewer (FastAPI + vanilla-JS/Cytoscape.js, read-only) and an MCP server (`idfgraph-mcp`, stdio) exposing `idf_*` tools so an agent can read, validate, and edit IDF files without opening the raw text. Each IDF object becomes a graph node; edges are the connections between objects.

## Commands

```bash
# Setup (Python 3, hatchling-backed pyproject.toml)
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt      # web viewer only
pip install -e .                     # adds the `idfgraph` and `idfgraph-mcp` entry points

# Web viewer (auto-opens browser at http://127.0.0.1:8000)
python -m idfgraph                                   # no file — pick/upload in UI
python -m idfgraph examples/PCMA_1_0_new_control.idf # preload a file
python -m idfgraph --idd idd/26.1.idd --no-browser --port 8000 --host 127.0.0.1

# MCP server (stdio; a real MCP client drives it, not a terminal)
idfgraph-mcp
```

No tests, no linter, no Makefile. Frontend has **no build step** — edit `web/*.js`/`*.css` directly; they're served verbatim under `/static`.

## Architecture: the pipeline

One data pipeline, IDF text → two front ends. Touching graph/query/write behavior means tracing it end to end:

```
parser.parse_idf       IDF text → list[IDFObject]   (order-preserving, round-trippable)
categories.categorize   obj_type → category          (first-match-wins, drives color/filter)
graphbuild.build_graph  objects → IDFGraph            (nodes + the TWO edge layers)
idd.py                  optional Energy+.idd → IDDInfo (hybrid edges + full-schema FieldSpecs)
model.Model              graph + schema → precomputed lookups + query methods
                          (search, get_object, trace, resolve; get_object replaces the
                          old inline object_detail lookup)
        │
        ├── cache.ModelCache    path → Model, mtime-invalidated, many files at once (MCP)
        ├── validate.py         field/object checks against the IDD schema
        ├── writer.py           splice-by-line-range edits, name-addressed, compact diffs
        ├── formats.py          compact-text renderers for MCP tool output
        ├── geometry.py         BuildingSurface/Fenestration/Shading → verts + tris (3D tab)
        │
        ├── server.py (FastAPI)   JSON over /api/* → web/app.js → Cytoscape graph + detail panel
        └── mcp_server.py (MCP)   idf_* tools over ModelCache + writer, stdio transport
```

`server.py` holds one global `STATE = Model()` (unchanged single-model behavior). `mcp_server.py` holds one `ModelCache` so many IDF files across a repo can be open at once — each tool call does `cache.get(path)` (re-parses only if the file's mtime changed) instead of a separate "load" step.

### Two edge layers (the core idea — see `graphbuild.py`)

- **`kind="ref"`** (green): a field value equals another object's Name. Directed `source → defining object`.
- **`kind="node"`** (yellow, "plumbing"): a value that is NOT a defined object name but is *shared* between objects — typically an EnergyPlus **system node name** (one component's outlet == next component's inlet). This is how HVAC/plant loops actually connect. Built from `value_index`; objects sharing a value form a clique. Groups with >`plumbing_max_owners` (10) owners are dropped as `suppressed_hubs` (a missed enum would otherwise create a hairball).

### Hybrid heuristic vs IDD mode — branch carefully

`build_graph` has two code paths gated by `use_idd`. **Any change to edge/name detection must handle BOTH.**

- **Heuristic** (default, works on any EnergyPlus version, no schema): name = object's first field; filtered by `_ENUM_STOPLIST` and `_UNNAMED_TYPE_PREFIXES` to suppress false positives (enum keywords, objects whose first field is data not a name). Any name match counts as a ref edge.
- **IDD/schema mode** (`--idd`, auto-discovered, or auto-fetched for MCP): `idd.py` reads `Energy+.idd` for, per object type, the name-defining field (`\reference`), reference fields (`\object-list`), and — beyond what `build_graph` needs — full per-field `FieldSpec`s (type, min/max, choices, required, `\min-fields`, `\reference-class-name` type-keyword lists) that `validate.py` checks against. Precise: only declared reference fields make ref edges; the schema's name field defines names. The stoplists are bypassed.

IDD resolution keys off the IDF's `Version` object. Web viewer (`idd.discover_idd`, local only): `$EPLUS_IDD` env override → project `./idd/<version>*.idd` → installed EnergyPlus dirs (mac/linux/win) → heuristic fallback. MCP path (`cache.ensure_idd`) additionally **downloads** the matching IDD from EnergyPlus's GitHub repo on a local miss (cached to `idd/<version>.idd`), then falls back to the nearest local version, then heuristic. `$IDFGRAPH_FETCH_IDD=0` disables the network fetch. `/api/meta` / `idf_overview` report which mode is live (`schema (precise)` vs `heuristic`).

### Validation and writes (MCP only — web viewer stays read-only)

- **`validate.py`**: `validate_field`/`validate_object` check a value/object against its `FieldSpec`(s). No IDD, or a type/field outside the schema's knowledge, returns a single `"unvalidated (...)"` note — **advisory, not blocking**. Everything the schema *can* speak to (bad range, bad enum, dangling `\object-list` ref, missing required field, duplicate name) blocks.
- **`writer.py`**: every write re-locates its target by uid (`type::name`) via the live `Model`, never a remembered line number. `apply_ops` is the single core (`set_field`/`add_object`/`delete_object` are one-op wrappers around it): stages all ops against local copies of the addressing indices (so a later op can reference an object an earlier op in the same batch renamed/added), then applies real-object edits/deletes as line-range splices **bottom-to-top** (so line numbers computed for one op are never invalidated by another op above it), and appends new objects once at the end. One write, one re-parse, one diff — only the touched region's lines change; the rest of the file is byte-identical.
- **Line numbers matter now**: `parser.py`'s `start_line`/`end_line` used to be display-only metadata; `writer.py` splices by them. `pending`/blank-line checks there use `.strip()`, not bare truthiness — a stale non-empty-but-whitespace `pending` silently freezes `cur_start` for every later object (this was a real, previously-dormant bug; keep that `.strip()` guard if touching that loop).

### API surface (consumed by `web/app.js`)

`GET /` (index.html) · `GET /api/meta` (categories, counts, idd mode) · `GET /api/examples` · `POST /api/load_example` · `POST /api/upload` · `GET /api/graph?categories=&plumbing=&refs=` (category-filtered nodes+edges) · `GET /api/object/{index}` (detail panel, now a thin wrapper over `Model.get_object`) · `GET /api/geometry` (surfaces for the 3D tab, `web/geo.js`).

### MCP tool surface (consumed by agents, see README for the full table)

`idf_overview` · `idf_search` · `idf_list` · `idf_get_object` · `idf_trace` · `idf_object_schema` · `idf_validate` · `idf_set_field` · `idf_add_object` · `idf_delete_object` · `idf_edit`. Addressing is name-first (`"Type::Name"`); numeric `#index` is a volatile fallback since indices are reassigned on every re-parse. Compact text by default, `format="json"` opt-in.

## Conventions & gotchas

- **Node id format**: `f"{obj_type}#{index}"` (`IDFObject.id`). `index` is stable *within one parse* (file order) and is the key used by `/api/object/{index}` and `Model.by_index`. It is **not** stable across writes — a delete/add re-parses the whole file and reassigns every index. Prefer `uid` (`type::normalized-name`) for anything that outlives one call.
- **EnergyPlus name matching is case-insensitive** — always compare via `parser.normalize_key` (strip + lower). Existing code relies on this everywhere, including `Model.name_to_index`/`uid_to_index`.
- **Numeric first fields are values, not names** (`_is_number`): e.g. `Version`, `Timestep`. `display_label` falls back to the type for these. Confirmed for the bundled 26.1 IDD: `idd.name_field` is index 0 for all 533 types, so `display_label` (a pure heuristic, IDD-unaware property on `IDFObject`) matching the schema's real name field is not a coincidence to preserve carelessly if that ever stops holding.
- **Field labels** come from DesignBuilder's trailing `!- Label` comments, captured by the parser. The parser is intentionally lenient (handles partial tokens across lines, missing trailing `;`).
- **Categories** (`categories.py`): rules are first-match-wins on lowercased `obj_type`. `DEFAULT_HIDDEN = ["Geometry", "Output"]` because geometry dominates node count (thousands of surfaces) and buries real connectivity. Adding an object family = add a rule + a color + a shape (three dicts must stay in sync).
- **Web viewer is read-only by design**; `IDFObject.to_idf()` round-trips a block and is what `writer.py` builds on for the MCP write tools. `to_idf()` normalizes spacing/labels for the block it rewrites — mid-block formatting oddities in an *edited* object aren't preserved, but everything outside that object's line range is untouched.
- **Path traversal**: `/api/load_example` deliberately reduces the name to `Path(name).name` before joining `EXAMPLES_DIR`. Keep that guard.
- **`\reference` vs `\reference-class-name`** in IDD parsing (`idd.py`): the former defines an object's *instance* name (`idd.reference_lists`); the latter registers the object's *type* as a member of a list (`idd.class_reference_lists`) — e.g. `Branch`'s "Component Object Type" field points at `validBranchEquipmentTypes`, whose valid values are type keywords like `Fan:VariableVolume`, not instance names. `validate.py`'s `_resolves_reference` checks both.
- **`WEB_DIR`/`EXAMPLES_DIR`/`PROJECT_IDD_DIR`** each try a package-bundled path first (`idfgraph/web`, etc. — populated by `pyproject.toml`'s `force-include` for a real wheel install), falling back to the repo-checkout sibling-of-`idfgraph/` layout (dev / editable install). Both must keep working.
- **Surface vertex-count index differs across EnergyPlus versions**: newer versions added a `Space Name` field, shifting the vertex start. Detection lives in `geometry.vertex_start`: candidates `(9, 10)` for surfaces/fenestration, `2` for shading. Relative coords = zone origin + clockwise Relative North only (Building North Axis ignored).
- Frontend libs (`web/vendor/`: cytoscape + fcose layout) are **vendored for offline use** — not from a package manager. `fcose` layout falls back to built-in `cose` if the extension fails to register.
- `idfgraph/__pycache__/*.pyc` is `.gitignore`d — don't re-add compiled bytecode to git.

## MCP knowledge graph

This repo is also indexed by the `code-review-graph` MCP server (see the project instructions). Prefer its tools (`semantic_search_nodes`, `query_graph`, `get_impact_radius`, `detect_changes`) over Grep/Glob/Read for exploration and review when the graph is populated.
