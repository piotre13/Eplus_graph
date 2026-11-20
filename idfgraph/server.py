"""FastAPI server: parse an IDF, build the graph, serve it to the browser.

The model is loaded dynamically: start the server with no file, then pick a
local example or upload an IDF from the frontend, and switch at any time.
The matching Energy+.idd is auto-discovered from the file's Version.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, UploadFile, File, Body
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .categories import CATEGORY_ORDER, DEFAULT_HIDDEN
from .geometry import build_geometry
from .model import Model


def _find_dir(name: str) -> Path:
    """Prefer a package-bundled copy (installed wheel: idfgraph/<name>);
    fall back to the repo-checkout layout (sibling of idfgraph/, dev /
    editable install) — both are populated by pyproject.toml's force-include."""
    here = Path(__file__).resolve().parent
    bundled = here / name
    return bundled if bundled.is_dir() else here.parent / name


WEB_DIR = _find_dir("web")
EXAMPLES_DIR = _find_dir("examples")


STATE = Model()


def _meta_dict() -> dict:
    ov = STATE.overview()
    if not ov["loaded"]:
        ov["examples_dir"] = str(EXAMPLES_DIR)
    return ov


def _list_examples() -> list[dict]:
    if not EXAMPLES_DIR.is_dir():
        return []
    out = []
    for p in sorted(EXAMPLES_DIR.glob("*.idf")):
        out.append({"name": p.name, "size_kb": round(p.stat().st_size / 1024)})
    return out


def create_app(idf_path: Optional[str] = None,
               idd_path: Optional[str] = None) -> FastAPI:
    if idf_path:
        STATE.load_path(idf_path, idd_path)
    app = FastAPI(title="IDF Graph")

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    def _require_loaded():
        if not STATE.loaded:
            raise HTTPException(409, "no model loaded")

    @app.get("/")
    def index():
        idx = WEB_DIR / "index.html"
        if not idx.exists():
            raise HTTPException(500, "web/index.html missing")
        return FileResponse(str(idx))

    @app.get("/api/meta")
    def meta():
        return _meta_dict()

    @app.get("/api/examples")
    def examples():
        return {"dir": str(EXAMPLES_DIR), "examples": _list_examples()}

    @app.post("/api/load_example")
    def load_example(name: str = Body(..., embed=True)):
        # Prevent path traversal: only accept a bare filename in EXAMPLES_DIR.
        safe = Path(name).name
        path = EXAMPLES_DIR / safe
        if not path.is_file():
            raise HTTPException(404, f"example not found: {safe}")
        STATE.load_path(str(path))
        return _meta_dict()

    @app.post("/api/upload")
    async def upload(file: UploadFile = File(...)):
        raw = await file.read()
        text = raw.decode("utf-8", errors="replace")
        name = file.filename or "uploaded.idf"
        STATE.load_text(text, name)
        return _meta_dict()

    @app.get("/api/graph")
    def graph(categories: Optional[str] = Query(None),
              plumbing: bool = Query(True), refs: bool = Query(True)):
        _require_loaded()
        g = STATE.graph
        if categories is not None:
            enabled = {c.strip() for c in categories.split(",") if c.strip()}
        else:
            enabled = {c for c in CATEGORY_ORDER if c not in DEFAULT_HIDDEN}
        visible_obj = {
            n.id for n in g.nodes if n.category in enabled
        }

        out_nodes = [_node_json(n) for n in g.nodes if n.id in visible_obj]
        out_edges = []
        for e in g.edges:
            if e.source not in visible_obj or e.target not in visible_obj:
                continue
            if e.kind == "node" and not plumbing:
                continue
            if e.kind == "ref" and not refs:
                continue
            out_edges.append(_edge_json(e))
        return {"nodes": out_nodes, "edges": out_edges,
                "visible_objects": len(visible_obj)}

    @app.get("/api/object/{index}")
    def object_detail(index: int):
        _require_loaded()
        detail = STATE.get_object(index)
        if detail is None:
            raise HTTPException(404, "object not found")
        return detail

    @app.get("/api/geometry")
    def geometry():
        _require_loaded()
        return build_geometry(STATE.objects)

    return app


def _node_json(n) -> dict:
    return {"data": {
        "id": n.id,
        "label": n.label,
        "category": n.category,
        "type": n.obj_type,
        "index": n.obj_index if n.obj_index is not None else -1,
        "degree": n.degree,
    }}


def _edge_json(e) -> dict:
    return {"data": {
        "id": f"{e.source}->{e.target}:{e.kind}",
        "source": e.source, "target": e.target,
        "kind": e.kind, "label": e.label,
    }}
