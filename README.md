# IDF Graph

Interactive graph viewer for **EnergyPlus IDF** files. Every node is an
EnergyPlus object; edges are the connections between them. Click a node to
inspect its raw text, parsed fields, and what it links to.

![IDF Graph — interactive view of an EnergyPlus model](docs/screenshot.png)

*Left: category filters, edge-type toggles, legend. Center: the object
graph (here the `CRAC system` AirLoopHVAC selected). Right: detail panel —
type, fields, references in/out, and shared-node (plumbing) connections.*

## Why

Reading raw IDF (or clicking through EP-Launch) makes it hard to see how
components wire together — especially HVAC/plant loops, where connectivity
runs through *system node names* rather than explicit object references.
This tool surfaces both.

## Two edge layers

- **Reference edges** (green, arrow): a field value equals another
  object's `Name` (e.g. a `Zone` referenced by `People`).
- **Plumbing edges** (yellow, dashed): a value that is *not* a defined
  object name but is shared between objects — typically a system node name
  (one component's outlet == the next component's inlet). Shown via small
  yellow diamond "connection" nodes. This is how air/water loops connect.

## Edge accuracy (hybrid)

By default, edges are detected heuristically (name matching, case-
insensitive) — works on **any** EnergyPlus version, no IDD needed. If you
pass `--idd Energy+.idd`, edges become *precise*: only fields the schema
declares as object references count, and the schema's name field is used.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run

Start the service with **no file** and pick/upload in the browser:

```bash
python -m idfgraph
# opens http://127.0.0.1:8000 -> a picker appears
```

In the picker you can:
- **drag & drop** an `.idf` (or *browse*), or
- **pick a local example** from the `examples/` folder.

Switch model any time via **“Change / upload model”** in the sidebar.

Optionally preload a file:

```bash
python -m idfgraph examples/PCMA_1_0_new_control.idf
```

Options:

```
--port 8000        port (default 8000)
--idd PATH         force a specific Energy+.idd (precise edges)
--no-browser       don't auto-open the browser
```

## Automatic version → IDD detection

On load, the tool reads the `Version` object (e.g. `9.4`, `26.1`) and tries
to find the matching `Energy+.idd` so edges can be detected *precisely*
(schema-aware) instead of heuristically. Search order:

1. `$EPLUS_IDD` — explicit path to an `.idd` (overrides everything)
2. project `./idd/` folder — drop files named with the version, e.g.
   `idd/9.4.idd`, `idd/V9-4-0-Energy+.idd`
3. installed EnergyPlus — standard locations:
   - macOS `/Applications/EnergyPlus-{maj}-{min}-*/Energy+.idd`
   - Linux `/usr/local/EnergyPlus-{maj}-{min}-*/Energy+.idd`
   - Windows `C:\EnergyPlusV{maj}-{min}-*\Energy+.idd`

If none is found, it falls back to the heuristic (works on any version).
The sidebar shows which mode is active (`schema (precise)` vs `heuristic`).

## Using the viewer

- **Categories** (sidebar): toggle object families. Geometry and Output are
  hidden by default — they dominate node count (a typical model has
  thousands of surfaces) and bury the connections you care about.
- **Plumbing** toggle: show/hide shared-node links.
- **Search**: jump to a node by name or type.
- **Click a node**: opens the detail panel — type, category, source lines,
  field table (with labels), references in/out, shared-node neighbors, and
  the raw IDF block. Reference values in the panel are clickable.

## Notes / limits

- Frontend is vendored (`web/vendor/`) — works offline.
- Very large category selections (>3000 nodes) prompt before layout.
- Read-only for now. The parser is round-trippable (`IDFObject.to_idf()`),
  so an edit/save mode can be added without reworking the core.

## Layout

```
idfgraph/        Python package
  parser.py      IDF text -> objects (round-trippable, captures field labels)
  categories.py  object type -> category, colors, default-hidden
  graphbuild.py  objects -> nodes + 2 edge layers
  idd.py         optional Energy+.idd reader (hybrid mode)
  server.py      FastAPI: /api/meta, /api/graph, /api/object/{i}
  __main__.py    CLI
web/             frontend (Cytoscape.js + fcose, vendored)
examples/        sample IDF files
```
