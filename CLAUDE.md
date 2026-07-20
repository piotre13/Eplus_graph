# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Interactive web viewer for **EnergyPlus IDF** files. Each IDF object becomes a graph node; edges are the connections between objects. A FastAPI backend parses the IDF and serves JSON; a vanilla-JS frontend renders it with Cytoscape.js. Read-only.

## Commands

```bash
# Setup (Python 3, no build system — plain venv + requirements)
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run (server + auto-opens browser at http://127.0.0.1:8000)
python -m idfgraph                                   # no file — pick/upload in UI
python -m idfgraph examples/PCMA_1_0_new_control.idf # preload a file
python -m idfgraph --idd idd/26.1.idd --no-browser --port 8000 --host 127.0.0.1
```

No tests, no linter, no `setup.py`/`pyproject.toml`, no Makefile. The package runs via `python -m idfgraph` only. Frontend has **no build step** — edit `web/*.js`/`*.css` directly; they're served verbatim under `/static`.

## Architecture: the pipeline

The whole app is one data pipeline, IDF text → browser. Touching graph behavior means tracing it end to end:

```
parser.parse_idf      IDF text → list[IDFObject]  (order-preserving, round-trippable)
categories.categorize  obj_type → category        (first-match-wins, drives color/filter)
graphbuild.build_graph objects → IDFGraph         (nodes + the TWO edge layers)
server.AppState         graph → precomputed lookups for the detail panel
server (FastAPI)        lookups → JSON over /api/*
web/app.js              JSON → Cytoscape graph + detail panel
```

### Two edge layers (the core idea — see `graphbuild.py`)

- **`kind="ref"`** (green): a field value equals another object's Name. Directed `source → defining object`.
- **`kind="node"`** (yellow, "plumbing"): a value that is NOT a defined object name but is *shared* between objects — typically an EnergyPlus **system node name** (one component's outlet == next component's inlet). This is how HVAC/plant loops actually connect. Built from `value_index`; objects sharing a value form a clique. Groups with >`plumbing_max_owners` (10) owners are dropped as `suppressed_hubs` (a missed enum would otherwise create a hairball).

### Hybrid heuristic vs IDD mode — branch carefully

`build_graph` has two code paths gated by `use_idd`. **Any change to edge/name detection must handle BOTH.**

- **Heuristic** (default, works on any EnergyPlus version, no schema): name = object's first field; filtered by `_ENUM_STOPLIST` and `_UNNAMED_TYPE_PREFIXES` to suppress false positives (enum keywords, objects whose first field is data not a name). Any name match counts as a ref edge.
- **IDD/schema mode** (`--idd` or auto-discovered): `idd.py` reads `Energy+.idd` for, per object type, the name-defining field (`\reference`) and reference fields (`\object-list`). Precise: only declared reference fields make ref edges; the schema's name field defines names. The stoplists are bypassed.

IDD auto-discovery (`idd.discover_idd`) keys off the IDF's `Version` object: `$EPLUS_IDD` env override → project `./idd/<version>*.idd` → installed EnergyPlus dirs (mac/linux/win). Falls back to heuristic if none found. `/api/meta` reports which mode is live (`schema (precise)` vs `heuristic`).

### Server state model — single global, single model

`server.STATE` is **one global mutable `AppState`**. Loading a model (CLI preload, `/api/load_example`, `/api/upload`) replaces the entire state and rebuilds all lookups. There is no per-session/per-user isolation and no concurrency safety — fine for the intended local single-user tool, but don't assume otherwise. `load_text` precomputes `ref_in`/`ref_out`/`obj_groups`/`node_label` so `/api/object/{index}` is a cheap dict lookup, not a recompute.

### API surface (consumed by `web/app.js`)

`GET /` (index.html) · `GET /api/meta` (categories, counts, idd mode) · `GET /api/examples` · `POST /api/load_example` · `POST /api/upload` · `GET /api/graph?categories=&plumbing=&refs=` (category-filtered nodes+edges) · `GET /api/object/{index}` (detail panel).

## Conventions & gotchas

- **Node id format**: `f"{obj_type}#{index}"` (`IDFObject.id`). `index` is stable file order and is the key used by `/api/object/{index}`. Don't reorder objects.
- **EnergyPlus name matching is case-insensitive** — always compare via `parser.normalize_key` (strip + lower). Existing code relies on this everywhere.
- **Numeric first fields are values, not names** (`_is_number`): e.g. `Version`, `Timestep`. `display_label` falls back to the type for these.
- **Field labels** come from DesignBuilder's trailing `!- Label` comments, captured by the parser. The parser is intentionally lenient (handles partial tokens across lines, missing trailing `;`).
- **Categories** (`categories.py`): rules are first-match-wins on lowercased `obj_type`. `DEFAULT_HIDDEN = ["Geometry", "Output"]` because geometry dominates node count (thousands of surfaces) and buries real connectivity. Adding an object family = add a rule + a color + a shape (three dicts must stay in sync).
- **Read-only by design**, but `IDFObject.to_idf()` round-trips a block — an edit/save mode can be added without reworking the parser.
- **Path traversal**: `/api/load_example` deliberately reduces the name to `Path(name).name` before joining `EXAMPLES_DIR`. Keep that guard.
- Frontend libs (`web/vendor/`: cytoscape + fcose layout) are **vendored for offline use** — not from a package manager. `fcose` layout falls back to built-in `cose` if the extension fails to register.

## MCP knowledge graph

This repo is also indexed by the `code-review-graph` MCP server (see the project instructions). Prefer its tools (`semantic_search_nodes`, `query_graph`, `get_impact_radius`, `detect_changes`) over Grep/Glob/Read for exploration and review when the graph is populated.
