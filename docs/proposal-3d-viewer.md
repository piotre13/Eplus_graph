# 3D Geometry Viewer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a "3D" tab to the web viewer that draws the IDF's zone/surface geometry, coloured by zone or by surface type, with click-to-inspect.

**Architecture:** New `idfgraph/geometry.py` turns `list[IDFObject]` into world-coordinate polygons + triangles; `GET /api/geometry` serves it; Three.js (vendored, UMD, no build step) renders one mesh per zone. Click reuses the existing `/api/object/{index}` detail panel.

**Tech Stack:** Python (stdlib only), FastAPI (existing), Three.js r147 UMD + `OrbitControls.js` vendored in `web/vendor/`, vanilla JS.

**Spec:** this file, "Design" section below (approved by the user in conversation, 2026-11-20). Plan lives here because the project's doc convention is `docs/proposal-*.md`, not `docs/superpowers/...`.

## Design (approved)

- **Shows:** `BuildingSurface:Detailed`, `FenestrationSurface:Detailed`, `Shading:Site:Detailed`, `Shading:Building:Detailed`. Windows semi-transparent so interior partitions stay visible.
- **Colour modes:** by zone / by surface type, selector + clickable legend that hides a zone or type.
- **Click:** opens the existing detail panel (name, type, fields) for that object. Jumping to the graph node is out of scope.
- **Perf:** one merged mesh per (zone), triangles precomputed server-side; must stay fluid at ~3000 surfaces (`MedSimEP20160519_4 NoCurvaEff_8.idf` has 3231).
- **Read-only.** No edits from 3D.
- **Non-goals:** `Wall:Exterior`-style simplified objects, `Shading:Zone:Detailed`, `Floor:Detailed`/`Roof:Detailed` etc., curved surfaces, cutting window holes in walls, Building North Axis rotation, click-to-graph-node.

## Global Constraints

- No new Python dependencies; no JS build step; Three.js vendored in `web/vendor/` for offline use (like Cytoscape).
- Name matching is case-insensitive: compare via `parser.normalize_key`.
- Do not hardcode `/Users/...` paths.
- Vertex layout drifts across EnergyPlus versions (`BuildingSurface:Detailed` gained "Space Name" in newer versions) — detect, never assume a fixed index.
- Heuristic/IDD modes are irrelevant here: geometry works with no IDD.
- `git commit` steps are checkpoints to **propose to the user**, not to run.

## Review Focus

- Vertex-count field at idx 9 (old) vs idx 10 (with Space Name) → both parse. Pinned in Task 1.
- Non-numeric / `autocalculate` / blank vertex values → surface skipped, no crash. Task 1.
- Concave polygon (L-shaped floor) → triangles cover exactly the polygon area. Task 1.
- `World` vs `Relative` coordinate system; zone origin + Relative North rotation. Task 1.
- Fenestration whose parent surface is missing → drawn under zone `"(unknown)"`, no crash. Task 1.
- IDF with no geometry → `{"zones": [], "surfaces": [], "bbox": null}` and the tab shows a message, not a blank canvas. Tasks 2 and 3.
- Huge coordinate offsets (e.g. GIS coordinates) → camera framed from bbox, not hardcoded. Task 3.

## File Structure

- Create `idfgraph/geometry.py` — pure functions, no FastAPI/Model imports.
- Create `tests/test_geometry.py` — plain `assert` functions, runnable with `PYTHONPATH=. .venv/bin/python tests/test_geometry.py` (pytest not installed in `.venv`; `test_*` names stay pytest-compatible).
- Modify `idfgraph/server.py` — add `/api/geometry`.
- Create `web/vendor/three.min.js`, `web/vendor/OrbitControls.js`; create `web/geo.js` (3D view logic, keeps `app.js` from growing); modify `web/index.html`, `web/style.css`, `web/app.js` (tab switching + invalidate on model load).
- Modify `README.md`, `CLAUDE.md` (one paragraph each).

---

### Task 1: Geometry extraction (`geometry.py`)

**Files:**
- Create: `idfgraph/geometry.py`
- Test: `tests/test_geometry.py`

**Interfaces:**
- Produces:
  - `vertex_start(fields: list[IDFField], count_idx_candidates: tuple[int, ...]) -> int | None` — returns the index of the first vertex coordinate. For each candidate index `c`, the layout is valid iff `fields[c]` is an integer `n >= 3` and `len(fields) - (c + 1) == 3 * n` (tolerate one trailing empty field). First valid candidate wins; none → `None`.
  - `triangulate(verts: list[tuple[float, float, float]]) -> list[tuple[int, int, int]]` — indices into `verts`; Newell normal → drop the dominant axis → ear clipping; degenerate (<3 verts or zero area) → `[]`.
  - `build_geometry(objects: list[IDFObject]) -> dict` returning
    `{"zones": [str], "surfaces": [Surface], "bbox": [[minx,miny,minz],[maxx,maxy,maxz]] | None}` where `Surface = {"index": int, "name": str, "kind": "surface"|"fenestration"|"shading", "type": str, "zone": str, "construction": str, "bc": str, "verts": [[x,y,z]], "tris": [[a,b,c]]}`. `index` is `IDFObject.index` (what `/api/object/{index}` takes). `zones` is the sorted list of distinct zone names (shading uses `"(shading)"`, orphan fenestration uses `"(unknown)"`).
- Field layouts (0-based): `BuildingSurface:Detailed` name 0, type 1, construction 2, zone 3, bc 4 (older) / 5 (with Space Name), Number-of-Vertices idx candidates `(9, 10)` (verified on all 5 examples: 9 = no Space Name, 10 = with it). `FenestrationSurface:Detailed` name 0, type 1, construction 2, parent surface 3, Number-of-Vertices idx candidates `(9, 10)` (verified: 9 on the examples); its zone = zone of the parent surface (case-insensitive name lookup). `Shading:Site:Detailed` / `Shading:Building:Detailed` name 0, count idx 2, type = `"Shading"`.
  - For `BuildingSurface:Detailed`, `bc` = `fields[c-5]` where `c` is the matched count index (stable across both layouts).
- Coordinates: read `GlobalGeometryRules` field 2 (`World`/`Absolute`/`Relative`; `Absolute` = `World`; default `Relative` if the object is missing). `Relative` → for surfaces/fenestration, rotate vertices about Z by the zone's "Direction of Relative North" (`Zone` field 1, degrees) then add zone origin (`Zone` fields 2,3,4). Shading and `World` → vertices used as-is.

- [ ] **Step 1: Write the failing tests** in `tests/test_geometry.py` (build IDF snippets as strings, `from idfgraph.parser import parse_idf`, `objs = parse_idf(text)`; `parse_idf(text: str) -> list[IDFObject]` (verified)):
  - `test_vertex_start_old_and_new_layout`: a 4-vertex `BuildingSurface:Detailed` written without Space Name (11 + 12 fields... NumVertices at idx 9) has `vertex_start(..., (9,10)) == 10`; the same with a Space Name field returns `11`.
  - `test_relative_adds_zone_origin`: Zone origin (10, 0, 0), square wall at x∈[0,1] → verts have x∈[10,11] with `Relative`; unchanged with `World`.
  - `test_relative_north_rotation`: zone Relative North 90, origin 0, vertex (1,0,0) → (0,1,0) within 1e-9.
  - `test_triangulate_concave_area`: L-shape `[(0,0,0),(2,0,0),(2,1,0),(1,1,0),(1,2,0),(0,2,0)]` → 4 triangles whose summed area == 3.0 within 1e-9.
  - `test_triangulate_degenerate`: 2 verts → `[]`; 3 collinear verts → `[]`.
  - `test_bad_vertex_value_skipped`: a surface with a vertex value `autocalculate` is absent from `surfaces`; a good sibling surface is present.
  - `test_fenestration_zone_from_parent`: window's `zone` equals its parent wall's zone; with a missing parent → `"(unknown)"`.
  - `test_no_geometry`: `build_geometry([])["bbox"] is None` and `surfaces == []`.
  - Finish the file with `if __name__ == "__main__":` running every `test_*` function and printing `ok`.

- [ ] **Step 2: Run** `PYTHONPATH=. .venv/bin/python tests/test_geometry.py` → expect `ImportError`/FAIL (no `idfgraph.geometry`).

- [ ] **Step 3: Implement** `vertex_start`, `triangulate`, `build_geometry` in `idfgraph/geometry.py` per the Interfaces above. Use `parser.normalize_key` for name lookups. Ear clipping: standard O(n²) with the orientation sign taken from the Newell normal's dominant axis.

- [ ] **Step 4: Run** `PYTHONPATH=. .venv/bin/python tests/test_geometry.py` → expect `ok`.

- [ ] **Step 5: Real-file check** (no assert, just numbers):
  `python -c "from idfgraph.parser import parse_idf; from idfgraph.geometry import build_geometry; import glob; [print(f, len((g:=build_geometry(parse_idf(open(f,errors='replace').read())))['surfaces']), len(g['zones'])) for f in glob.glob('examples/*.idf')]"`
  Expected: surfaces count ≈ `BuildingSurface:Detailed` + fenestration + shading counts per file (e.g. 6+ for the CRAC file, ≥3231 for MedSim), no exception.

- [ ] **Step 6: Checkpoint (propose to user):** `git add idfgraph/geometry.py tests/test_geometry.py && git commit -m "feat: geometry extraction for 3D viewer"`

---

### Task 2: `/api/geometry` endpoint

**Files:**
- Modify: `idfgraph/server.py` (next to `/api/object/{index}`, ~line 125)

**Interfaces:**
- Consumes: `build_geometry(objects) -> dict` (Task 1).
- Produces: `GET /api/geometry` → the dict above as JSON; 4xx via the existing `_require_loaded()` when no model is loaded.

- [ ] **Step 1: Add** `@app.get("/api/geometry")` calling `_require_loaded()` then `return build_geometry(STATE.objects)`.
- [ ] **Step 2: Verify** with the server running (`python -m idfgraph --no-browser --port 8000 examples/PCMA_1_0_new_control.idf`): `curl -s localhost:8000/api/geometry | python -c "import sys,json; g=json.load(sys.stdin); print(len(g['surfaces']), g['zones'][:3], g['bbox'])"` → non-zero surfaces, sensible bbox. Then with no file loaded: expect the same error the other endpoints give.
- [ ] **Step 3: Time the big file:** load `MedSimEP...idf` and `curl -s -o /dev/null -w '%{time_total} %{size_download}\n' localhost:8000/api/geometry` → note the numbers; if > ~3 s or > ~15 MB, report to the user before continuing (round coordinates to 4 decimals in `build_geometry` is the first lever).
- [ ] **Step 4: Checkpoint (propose):** `git commit -m "feat: /api/geometry endpoint"`

---

### Task 3: 3D tab + rendering

**Files:**
- Create: `web/vendor/three.min.js`, `web/vendor/OrbitControls.js`, `web/geo.js`
- Modify: `web/index.html`, `web/style.css`, `web/app.js`

**Interfaces:**
- Consumes: `GET /api/geometry` (Task 2); `showDetail(index)` and `el()` from `app.js`.
- Produces: global `window.Geo = { show(), hide(), invalidate() }` in `geo.js`. `show()` lazily fetches geometry (once per model) and renders; `invalidate()` drops the cached data (called from `app.js`'s `loadModel`); `hide()` pauses the render loop.

- [ ] **Step 1: Vendor Three** — three@0.147.0 is the last release shipping UMD `build/three.min.js` and `examples/js/controls/OrbitControls.js`. `curl -L` them from `https://cdn.jsdelivr.net/npm/three@0.147.0/build/three.min.js` and `.../examples/js/controls/OrbitControls.js` into `web/vendor/`. Check both files are non-empty and `three.min.js` starts with a license header; if either 404s, stop and tell the user (don't switch to ES modules silently).
- [ ] **Step 2: Tabs** — in `index.html` add `<div id="viewtabs">` with two buttons (`data-view="graph"`, `data-view="geo"`) above `#cy`, a `<div id="geo" class="hidden"></div>` sibling of `#cy`, and `<script>` tags for the two vendor files and `geo.js` (before `app.js`). In `app.js` add click handling: Graph → show `#cy`, `Geo.hide()`; 3D → hide `#cy`, show `#geo`, `Geo.show()`. Call `Geo.invalidate()` in `loadModel`. CSS: `#geo` fills the same area as `#cy`.
- [ ] **Step 3: Render** in `geo.js`: scene + `PerspectiveCamera` + `OrbitControls` + `AmbientLight`/`DirectionalLight`; z-up (`camera.up.set(0,0,1)`). Per zone, merge its surface/shading polygons into one `BufferGeometry` from `verts`/`tris` (`MeshStandardMaterial`, `side: DoubleSide`, `flatShading`); fenestration in a separate transparent mesh (`opacity: 0.35`, `polygonOffset: true, polygonOffsetFactor: -2`). Add `EdgesGeometry` outlines on the surfaces for readability. Frame the camera from `bbox`. Resize with the container. Empty geometry → show "No geometry found in this IDF" in `#geo`.
- [ ] **Step 4: Verify** (manual, in browser at http://127.0.0.1:8000): load `PCMA_1_0_new_control.idf` → building appears, orbit/zoom works, windows visible; load `MedSimEP...idf` → still interactive (orbit stays smooth); load `1ZoneDataCenterCRAC...idf` (World coordinates) → correct box; switch Graph ↔ 3D several times with no console errors; switch model while on the 3D tab → geometry refreshes.
- [ ] **Step 5: Checkpoint (propose):** `git commit -m "feat: 3D tab with Three.js rendering"`

---

### Task 4: Colour modes, legend, click-to-inspect

**Files:**
- Modify: `web/geo.js`, `web/index.html` (selector + legend container), `web/style.css`

**Interfaces:**
- Consumes: surface dicts (`zone`, `type`, `kind`, `index`) from Task 1; `showDetail(index: number)` from `app.js`.
- Produces: nothing new for other tasks.

- [ ] **Step 1: Colour selector** — `<select id="geocolor">` with `zone` / `type`. Zone palette: generate by index with HSL golden-angle hue stepping (stable per `zones` order); type palette: fixed map for `Wall, Floor, Roof, Ceiling, Window, Door, GlassDoor, Shading`, fallback grey. Mesh grouping: to recolour cheaply, keep per-vertex colour attributes (not one material per colour) so switching mode rewrites the colour buffer only.
- [ ] **Step 2: Legend** — list of the current mode's keys with colour swatches; clicking an entry toggles visibility of those surfaces (implement as zero-alpha/skip via a per-vertex visibility flag or by rebuilding the index buffer — pick the simpler one that stays smooth at 3000 surfaces).
- [ ] **Step 3: Click** — `Raycaster` on `pointerup` if the pointer moved < 4 px since `pointerdown` (so orbit drags don't select); map `faceIndex` → surface `index` via a precomputed range table; call `showDetail(index)` (the shared `#panel` is already positioned over the main area — verify it's visible in 3D) and highlight the picked surface (emissive tint or an overlay outline); clicking empty space clears it.
- [ ] **Step 4: Verify** (manual): colour switch updates without rebuild lag on MedSim; hiding a zone via legend hides exactly its surfaces; clicking a wall shows that wall's name/type in the panel; a drag does not trigger a click; clicking a window selects the window, not the wall behind it.
- [ ] **Step 5: Checkpoint (propose):** `git commit -m "feat: 3D colour modes, legend and click-to-inspect"`

---

### Task 5: Docs

**Files:**
- Modify: `README.md`, `CLAUDE.md`

- [ ] **Step 1:** README: one short section "3D view" (what it draws, colour modes, limitations from the Non-goals list). CLAUDE.md: add `geometry.py` to the pipeline diagram and `GET /api/geometry` to the API surface; add one gotcha line: *vertex-count index differs across EnergyPlus versions (`Space Name`), detection lives in `geometry.vertex_start`; Relative coords = zone origin + Relative North only (Building North Axis ignored)*.
- [ ] **Step 2: Checkpoint (propose):** `git commit -m "docs: 3D viewer"`

---

## Self-review

- **Spec coverage:** surfaces/fenestration/shading → T1; colour modes + legend → T4; click → T4; perf at ~3000 surfaces → T2 (timing gate) + T3/T4 manual checks; read-only/non-goals → no write path anywhere; vendored lib → T3.
- **Type consistency:** `build_geometry` → dict consumed by T2 (`/api/geometry`) and T3/T4 (`verts`, `tris`, `zone`, `type`, `kind`, `index`); `showDetail(index)` unchanged.
- **Known shortcut:** windows are overlaid on walls (walls aren't cut); a `shortcut:` comment goes in `geo.js` at the window material (upgrade: boolean-subtract window polygons from the parent wall's triangulation).
- **Verified (2026-11-20):** vertex-count indices on all 5 examples (surface 9/10, fenestration 9, shading 2); no `autocalculate` in the count field. Fenestration idx 10 and `Shading:Site` are unverified.
