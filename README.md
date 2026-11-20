# IDF Graph

Turns an **EnergyPlus IDF** file into a graph — every object is a node,
every connection between objects is an edge. Two ways in: an interactive
browser viewer, and an MCP server (`idf_*` tools) for coding agents to read,
validate, and edit IDF files without ever opening the raw text.

![IDF Graph — interactive view of an EnergyPlus model](docs/screenshot.png)

*Left: category filters, edge-type toggles, legend. Center: the object
graph (here the `CRAC system` AirLoopHVAC selected). Right: detail panel —
type, fields, references in/out, and shared-node (plumbing) connections.*

## Why

Reading raw IDF (or clicking through EP-Launch) makes it hard to see how
components wire together — especially HVAC/plant loops, where connectivity
runs through *system node names* rather than explicit object references.
A real IDF also runs to millions of tokens, so an LLM agent reading it raw
burns most of its context re-deriving structure that's cheap to extract
once, up front. This tool extracts that structure once and serves it both
ways: to a browser, and to an agent.

## Features

- **Interactive graph viewer** — category filters, search, click-through
  detail panel, two edge layers (see below).
- **Hybrid edge detection** — heuristic name-matching by default (any
  EnergyPlus version, no schema needed); precise schema-aware mode when an
  `Energy+.idd` is available, auto-discovered or auto-fetched.
- **MCP server** (`idfgraph-mcp`) — 11 `idf_*` tools to read, describe,
  generate, correct, and modify IDF files at a fraction of raw-file token
  cost (benchmark below).
- **Full schema validation** — type, range, choice-enum, required fields,
  and object-reference existence, checked against the IDD.
- **Byte-identical writes** — edits splice only the touched object's line
  range; the rest of the file never changes.

## Installation

### Web viewer only

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### MCP server too (adds the `idfgraph-mcp` command)

```bash
pip install -e .
# or, once published: pipx install idfgraph / uvx idfgraph-mcp
```

No build step for the frontend — `web/*.js`/`*.css` are served as-is.

## Usage

### Web viewer

```bash
python -m idfgraph
# opens http://127.0.0.1:8000 with a file picker
```

- **Drag & drop** an `.idf`, or pick one of the bundled `examples/`.
- Switch models any time via **"Change / upload model"** in the sidebar.
- **Categories** (sidebar): toggle object families on/off. Geometry and
  Output are hidden by default — they dominate node count and bury the
  connections you actually care about.
- **Plumbing** toggle: show/hide shared-node links.
- **Search**: jump to a node by name or type.
- **Click a node**: detail panel — type, category, source lines, field
  table, references in/out, shared-node neighbors, raw IDF block.
  Reference values in the panel are clickable.

Optionally preload a file and pass flags:

```bash
python -m idfgraph examples/PCMA_1_0_new_control.idf --idd idd/26.1.idd --no-browser --port 8000
```

| Flag | Meaning |
|---|---|
| `--port` | port (default 8000) |
| `--idd PATH` | force a specific `Energy+.idd` (precise edges) |
| `--no-browser` | don't auto-open the browser |

### 3D view

The **3D** tab draws the building envelope from `BuildingSurface:Detailed`,
`FenestrationSurface:Detailed`, and `Shading:Site:Detailed` /
`Shading:Building:Detailed`.

- **Colour** by zone or by surface type, with a legend.
- **Click a surface** to open its details in the same panel as the graph.

Limitations:
- Simplified objects are not drawn (e.g. `Wall:Exterior`,
  `Shading:Zone:Detailed`), and curved surfaces are skipped.
- Windows are overlaid on walls; walls are not cut.
- Building North Axis is ignored (only zone origin and Relative North apply).

### MCP tools (for coding agents)

Register with Claude Code:

```bash
claude mcp add idf -- idfgraph-mcp
```

or drop the bundled `.mcp.json` into a project (already present at this
repo's root). For a *different* EnergyPlus repo, copy
`skills/idf-graph/SKILL.md` there too and add to that repo's `CLAUDE.md`:

```markdown
## MCP Tools: idf-graph

This repo has EnergyPlus `.idf` files. Prefer the `idf_*` MCP tools over
raw `Read` for any `.idf` task — they're token-efficient and schema-aware.
See `skills/idf-graph/SKILL.md` for the read/generate/fix workflow.
```

Every tool takes a `path` (loaded/re-parsed on demand, cached until the
file's mtime changes) and addresses objects **by name**: `"Type::Name"`
(or a bare unique name). A numeric `#index` works too but is volatile — it
shifts after any add/delete, so don't rely on it across calls.

| Tool | Does | Verb |
|---|---|---|
| `idf_overview(path)` | version, IDD mode, counts by category, hubs | read |
| `idf_search(path, query, type?, category?)` | find objects | read |
| `idf_list(path, category?, type?)` | enumerate a class | read |
| `idf_get_object(path, ref)` | one object: fields, refs, plumbing | read |
| `idf_trace(path, ref, depth, edge)` | BFS connectivity ("what's on this loop") | describe |
| `idf_object_schema(otype)` | IDD field order/types/ranges/choices/required | generate |
| `idf_validate(path, ref?)` | schema issues for one object or the whole file | correct |
| `idf_set_field(path, ref, field, value)` | edit one field, validated | correct/modify |
| `idf_add_object(path, otype, fields)` | insert a schema-correct object | generate |
| `idf_delete_object(path, ref)` | remove an object (warns on dangling refs) | modify |
| `idf_edit(path, ops=[...])` | batch of the above, one round-trip, one diff | modify |

Typical flow: `idf_overview` to orient → `idf_search`/`idf_trace` to find
what you need → `idf_get_object` to read it → `idf_object_schema` before
generating something new → `idf_validate` + `idf_set_field` to fix
something. Every write is schema-validated by default and rejected with
the specific issue list on failure — nothing is written half-valid.

Each tool defaults to compact text; pass `format="json"` for the
underlying structured data instead.

## Architecture

One pipeline, two front ends:

```
parser.parse_idf       IDF text -> list[IDFObject]   (round-trippable)
categories.categorize  obj_type -> category           (drives color/filter)
graphbuild.build_graph objects -> IDFGraph             (nodes + 2 edge layers)
idd.py                 optional Energy+.idd -> schema  (precise mode + validation)
model.Model             graph + schema -> lookups + query methods
       │                              (search, get_object, trace, resolve)
       ├── cache.ModelCache    many files at once, mtime-invalidated
       ├── validate.py         field/object checks against the schema
       ├── writer.py           splice-by-line-range edits, name-addressed
       │
       ├── server.py (FastAPI)  ── the browser viewer
       └── mcp_server.py (MCP)  ── the idf_* tools, over ModelCache + writer
```

**Two edge layers** (`graphbuild.py`):
- **Reference edges** — a field value equals another object's `Name`
  (e.g. a `Zone` referenced by `People`).
- **Plumbing edges** — a value that is *not* a defined object name but is
  *shared* between objects — typically an EnergyPlus **system node name**
  (one component's outlet == the next one's inlet). This is how
  HVAC/plant loops actually connect, and reference edges alone miss it.

**Hybrid heuristic vs. schema mode**: by default, edges are detected by
case-insensitive name matching — works on any EnergyPlus version, no IDD
needed. If a matching `Energy+.idd` is found (or fetched), edges become
*precise*: only fields the schema declares as object references count,
and the schema's own name field is used instead of guessing "first
field = name." The IDD is auto-discovered from the model's `Version`
object — `$EPLUS_IDD` override → project `idd/` folder → installed
EnergyPlus → (MCP path only) **downloaded on demand** from EnergyPlus's
GitHub repo and cached locally. Set `IDFGRAPH_FETCH_IDD=0` to disable
the network fetch.

**Validation** (`validate.py`) reuses the same `Energy+.idd` schema:
type/range/choice-enum checks, required-field and min-fields checks, and
object-reference existence checks (including EnergyPlus's type-keyword
reference lists, like `Branch`'s equipment-type fields). No IDD, or an
object type outside the schema, degrades to an "unvalidated" note rather
than blocking — writes still succeed, same philosophy as the heuristic
edge-detection fallback.

**Writes** (`writer.py`) never touch more of the file than necessary: the
edited/new object is rendered with `IDFObject.to_idf()`, spliced into the
file by the object's original line range (batches apply bottom-to-top so
earlier line numbers stay valid), and only that region shows up in the
diff. New objects are appended at the end so every other object's index
and line range stays valid.

### Layout

```
idfgraph/          Python package
  parser.py        IDF text -> objects (round-trippable, captures field labels)
  categories.py    object type -> category, colors, default-hidden
  graphbuild.py    objects -> nodes + 2 edge layers
  idd.py           Energy+.idd reader: hybrid-mode refs + full-schema FieldSpecs,
                   fetch_idd (on-demand download)
  model.py         Model: one loaded IDF + lookups + query methods (search,
                   get_object, trace, resolve) — shared by server.py and mcp_server.py
  cache.py         ModelCache: load-by-path, mtime-invalidated, many files at once
  validate.py      field/object validation against the IDD schema
  writer.py        splice-by-line-range writes (set_field/add_object/delete_object/
                   apply_ops), name-addressed, compact diffs
  formats.py       compact-text renderers for the MCP tools
  server.py        FastAPI: /api/meta, /api/graph, /api/object/{i}
  mcp_server.py    MCP server (FastMCP, stdio): the idf_* tools
  __main__.py      CLI (web viewer)
web/               frontend (Cytoscape.js + fcose, vendored)
examples/          sample IDF files
idd/               bundled/cached Energy+.idd files
skills/idf-graph/  SKILL.md for agents adopting the MCP tools
```

## Token benchmark

Measured on `examples/MedSimEP20160519_4 NoCurvaEff_8.idf` (8.4 MB, 7,254
objects) for the question *"what serves zone Block1:P01X01Apartments, and
what's its equipment list?"* (`cl100k_base` token count):

| Approach | Tokens |
|---|---:|
| Raw full-file read | 2,483,242 |
| `grep` for the zone name + surrounding context (250 hits) | 42,358 |
| `idf_overview` + `idf_trace` + `idf_get_object` | 1,502 |

**~1,650x** fewer tokens than reading the file, **~28x** fewer than a
realistic `grep`-and-read-context baseline.

## Notes / limits

- Frontend is vendored (`web/vendor/`) — works offline.
- Very large category selections (>3000 nodes) prompt before layout.
- The browser viewer is read-only by design. The parser is round-trippable
  (`IDFObject.to_idf()`), which is what the MCP server's write tools
  (`idf_set_field` etc.) build on.
- `idf_object_schema` needs an IDD for the object type in question;
  without one it says so rather than guessing.
