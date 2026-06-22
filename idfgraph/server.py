"""FastAPI server: parse an IDF, build the graph, serve it to the browser.

The model is loaded dynamically: start the server with no file, then pick a
local example or upload an IDF from the frontend, and switch at any time.
The matching Energy+.idd is auto-discovered from the file's Version.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, UploadFile, File, Body
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .parser import (parse_idf, IDFObject, normalize_key, _is_number,
                     extract_version, version_major_minor)
from .graphbuild import build_graph, IDFGraph
from .categories import (CATEGORY_ORDER, DEFAULT_HIDDEN, CATEGORY_COLORS,
                         CATEGORY_SHAPES)
from .idd import load_idd, discover_idd, IDDInfo

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


class AppState:
    def __init__(self):
        self.loaded: bool = False
        self.filename: str = ""
        self.version: Optional[str] = None
        self.idd_path: Optional[str] = None
        self.objects: list[IDFObject] = []
        self.graph: Optional[IDFGraph] = None
        self.idd: Optional[IDDInfo] = None
        self._reset_lookups()

    def _reset_lookups(self):
        self.by_index: dict[int, IDFObject] = {}
        self.id_to_index: dict[str, int] = {}
        self.ref_out: dict[str, list[tuple[str, str]]] = {}
        self.ref_in: dict[str, list[tuple[str, str]]] = {}
        # plumbing: obj id -> list of (shared value, [other obj ids])
        self.obj_groups: dict[str, list[tuple[str, list[str]]]] = {}
        self.node_label: dict[str, str] = {}

    def load_text(self, text: str, filename: str,
                  idd_path: Optional[str] = None):
        self.objects = parse_idf(text)
        self.filename = filename
        self.version = extract_version(self.objects)
        mm = version_major_minor(self.version)
        # Explicit IDD wins; otherwise auto-discover by version.
        self.idd_path = idd_path or discover_idd(mm)
        self.idd = load_idd(self.idd_path) if self.idd_path else None
        self.graph = build_graph(self.objects, idd=self.idd)

        self._reset_lookups()
        self.by_index = {o.index: o for o in self.objects}
        self.id_to_index = {o.id: o.index for o in self.objects}
        for n in self.graph.nodes:
            self.node_label[n.id] = n.label
        for e in self.graph.edges:
            if e.kind == "ref":
                self.ref_out.setdefault(e.source, []).append((e.target, e.label))
                self.ref_in.setdefault(e.target, []).append((e.source, e.label))
        for value, members in self.graph.shared_groups:
            for m in members:
                others = [x for x in members if x != m]
                self.obj_groups.setdefault(m, []).append((value, others))
        self.loaded = True

    def load_path(self, path: str, idd_path: Optional[str] = None):
        with open(path, "r", errors="replace") as fh:
            text = fh.read()
        self.load_text(text, os.path.basename(path), idd_path)


STATE = AppState()


def _meta_dict() -> dict:
    if not STATE.loaded:
        return {"loaded": False, "examples_dir": str(EXAMPLES_DIR)}
    g = STATE.graph
    cats = [
        {
            "name": c,
            "count": g.category_counts.get(c, 0),
            "color": CATEGORY_COLORS.get(c, "#ccc"),
            "shape": CATEGORY_SHAPES.get(c, "ellipse"),
            "default_hidden": c in DEFAULT_HIDDEN,
        }
        for c in CATEGORY_ORDER
        if c != "Connection" and g.category_counts.get(c, 0) > 0
    ]
    return {
        "loaded": True,
        "filename": STATE.filename,
        "version": STATE.version,
        "object_count": len(STATE.objects),
        "node_count": len(g.nodes),
        "edge_count": len(g.edges),
        "categories": cats,
        "idd": {
            "loaded": bool(STATE.idd and STATE.idd.loaded),
            "path": STATE.idd_path,
            "mode": "schema (precise)" if (STATE.idd and STATE.idd.loaded)
                    else "heuristic",
        },
        "suppressed_hubs": [
            {"value": v, "degree": d} for v, d in g.suppressed_hubs
        ],
    }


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
        o = STATE.by_index.get(index)
        if o is None:
            raise HTTPException(404, "object not found")
        oid = o.id
        rows = []
        for pos, f in enumerate(o.fields):
            v = f.value.strip()
            ref_index = None
            if v and not _is_number(v):
                for tgt_id, lbl in STATE.ref_out.get(oid, []):
                    if normalize_key(lbl) == normalize_key(v):
                        ref_index = STATE.id_to_index.get(tgt_id)
                        break
            rows.append({
                "label": f.label or f"Field {pos + 1}",
                "value": f.value,
                "ref_index": ref_index,
            })

        def ref_list(pairs):
            seen = set()
            out = []
            for tid, lbl in pairs:
                ti = STATE.id_to_index.get(tid)
                if ti is None or ti in seen:
                    continue
                seen.add(ti)
                out.append({"index": ti, "label": STATE.node_label.get(tid, ""),
                            "via": lbl, "type": STATE.by_index[ti].obj_type})
            return out

        plumbing = []
        for value, others in STATE.obj_groups.get(oid, []):
            neigh = []
            for m in others:
                mi = STATE.id_to_index.get(m)
                if mi is not None:
                    neigh.append({"index": mi,
                                  "label": STATE.node_label.get(m, ""),
                                  "type": STATE.by_index[mi].obj_type})
            if neigh:
                plumbing.append({"name": value, "neighbors": neigh})

        return {
            "index": o.index,
            "type": o.obj_type,
            "name": o.display_label,
            "category": o.category,
            "start_line": o.start_line,
            "end_line": o.end_line,
            "fields": rows,
            "raw_text": o.raw_text,
            "references_out": ref_list(STATE.ref_out.get(oid, [])),
            "references_in": ref_list(STATE.ref_in.get(oid, [])),
            "plumbing": plumbing,
        }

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
