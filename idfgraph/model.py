"""Model: one loaded IDF file + precomputed lookups + query methods.

Lifted out of server.AppState so the same in-memory representation can be
shared by the FastAPI web viewer and (later) an MCP server holding many
Models at once, instead of being tied to one global. No behavior change for
the web viewer — server.py's routes become thin wrappers over these methods.
"""

from __future__ import annotations

import os
from collections import deque
from typing import Callable, Optional

from .parser import (parse_idf, IDFObject, normalize_key, _is_number,
                     extract_version, version_major_minor)
from .graphbuild import build_graph, IDFGraph
from .categories import CATEGORY_ORDER, DEFAULT_HIDDEN, CATEGORY_COLORS, CATEGORY_SHAPES
from .idd import load_idd, discover_idd, IDDInfo


class Model:
    """One loaded IDF: parsed objects, graph, and lookups for querying it."""

    def __init__(self):
        self.loaded: bool = False
        self.path: Optional[str] = None
        self.mtime: Optional[float] = None
        self.filename: str = ""
        self.text: str = ""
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
        # addressing: normalized display name -> [indices] (dupes possible
        # across types); "type::normname" -> index (unique).
        self.name_to_index: dict[str, list[int]] = {}
        self.uid_to_index: dict[str, int] = {}
        # obj id -> [(neighbor id, edge kind, edge label, direction)]
        # direction is "out"/"in" for ref edges (source->target), "both" for
        # node (plumbing) edges, which have no inherent direction.
        self.adjacency: dict[str, list[tuple[str, str, str, str]]] = {}

    def load_text(self, text: str, filename: str,
                  idd_path: Optional[str] = None,
                  idd_cache: Optional[dict[str, IDDInfo]] = None,
                  idd_resolver: Optional[Callable[[Optional[str]], Optional[str]]] = None):
        """Parse `text` and rebuild the graph + lookups.

        `idd_cache`, if given, is a path -> IDDInfo map to reuse across many
        Models (an IDD can be multiple MB; cache.ModelCache shares one across
        every file of the same EnergyPlus version). None (the default)
        preserves the original always-reparse behavior.

        `idd_resolver(major_minor) -> path|None` decides which IDD to use
        when `idd_path` isn't given explicitly; defaults to the pure-local
        `idd.discover_idd`. cache.ModelCache passes `cache.ensure_idd`
        instead, which can fetch an IDD on demand — Model itself stays free
        of any network dependency either way.
        """
        self.objects = parse_idf(text)
        self.filename = filename
        self.text = text
        self.version = extract_version(self.objects)
        mm = version_major_minor(self.version)
        resolver = idd_resolver or discover_idd
        # Explicit IDD wins; otherwise resolve by version.
        self.idd_path = idd_path or resolver(mm)
        self.idd = None
        if self.idd_path:
            try:
                self.idd = self._load_idd_cached(idd_cache)
            except OSError:
                # Missing/unreadable IDD (bad override, stale fetch, ...) —
                # degrade to heuristic mode rather than fail the whole load.
                self.idd = None
        self.graph = build_graph(self.objects, idd=self.idd)

        self._reset_lookups()
        self.by_index = {o.index: o for o in self.objects}
        self.id_to_index = {o.id: o.index for o in self.objects}
        for o in self.objects:
            key = normalize_key(o.display_label)
            self.name_to_index.setdefault(key, []).append(o.index)
            uid = f"{o.obj_type.strip().lower()}::{key}"
            self.uid_to_index.setdefault(uid, o.index)
        for n in self.graph.nodes:
            self.node_label[n.id] = n.label
        for e in self.graph.edges:
            if e.kind == "ref":
                self.ref_out.setdefault(e.source, []).append((e.target, e.label))
                self.ref_in.setdefault(e.target, []).append((e.source, e.label))
                self.adjacency.setdefault(e.source, []).append(
                    (e.target, e.kind, e.label, "out"))
                self.adjacency.setdefault(e.target, []).append(
                    (e.source, e.kind, e.label, "in"))
            else:
                self.adjacency.setdefault(e.source, []).append(
                    (e.target, e.kind, e.label, "both"))
                self.adjacency.setdefault(e.target, []).append(
                    (e.source, e.kind, e.label, "both"))
        for value, members in self.graph.shared_groups:
            for m in members:
                others = [x for x in members if x != m]
                self.obj_groups.setdefault(m, []).append((value, others))
        self.loaded = True

    def load_path(self, path: str, idd_path: Optional[str] = None,
                  idd_cache: Optional[dict[str, IDDInfo]] = None,
                  idd_resolver: Optional[Callable[[Optional[str]], Optional[str]]] = None):
        with open(path, "r", errors="replace") as fh:
            text = fh.read()
        self.path = os.path.abspath(path)
        self.mtime = os.path.getmtime(path)
        self.load_text(text, os.path.basename(path), idd_path, idd_cache, idd_resolver)

    def _load_idd_cached(self, idd_cache: Optional[dict[str, IDDInfo]]) -> IDDInfo:
        if idd_cache is None:
            return load_idd(self.idd_path)
        cached = idd_cache.get(self.idd_path)
        if cached is None:
            cached = load_idd(self.idd_path)
            idd_cache[self.idd_path] = cached
        return cached

    # ---- query methods (pure, return plain dicts/lists) -------------------

    def overview(self) -> dict:
        if not self.loaded:
            return {"loaded": False}
        g = self.graph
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
            "filename": self.filename,
            "version": self.version,
            "object_count": len(self.objects),
            "node_count": len(g.nodes),
            "edge_count": len(g.edges),
            "categories": cats,
            "idd": {
                "loaded": bool(self.idd and self.idd.loaded),
                "path": self.idd_path,
                "mode": "schema (precise)" if (self.idd and self.idd.loaded)
                        else "heuristic",
            },
            "suppressed_hubs": [
                {"value": v, "degree": d} for v, d in g.suppressed_hubs
            ],
        }

    def resolve(self, ref) -> Optional[int]:
        """Resolve an index / 'type::name' / bare name into an object index.

        Bare-name lookups that match more than one object are ambiguous and
        return None — callers needing a definite answer should use the
        'type::name' form instead of guessing.
        """
        if isinstance(ref, int):
            return ref if ref in self.by_index else None
        s = str(ref).strip()
        if not s:
            return None
        if s.lstrip("-").isdigit():
            i = int(s)
            return i if i in self.by_index else None
        if "::" in s:
            otype, _, name = s.partition("::")
            uid = f"{otype.strip().lower()}::{normalize_key(name)}"
            return self.uid_to_index.get(uid)
        matches = self.name_to_index.get(normalize_key(s))
        if not matches:
            return None
        return matches[0] if len(matches) == 1 else None

    def get_object(self, index: int) -> Optional[dict]:
        o = self.by_index.get(index)
        if o is None:
            return None
        oid = o.id
        rows = []
        for pos, f in enumerate(o.fields):
            v = f.value.strip()
            ref_index = None
            if v and not _is_number(v):
                for tgt_id, lbl in self.ref_out.get(oid, []):
                    if normalize_key(lbl) == normalize_key(v):
                        ref_index = self.id_to_index.get(tgt_id)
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
                ti = self.id_to_index.get(tid)
                if ti is None or ti in seen:
                    continue
                seen.add(ti)
                out.append({"index": ti, "label": self.node_label.get(tid, ""),
                            "via": lbl, "type": self.by_index[ti].obj_type})
            return out

        plumbing = []
        for value, others in self.obj_groups.get(oid, []):
            neigh = []
            for m in others:
                mi = self.id_to_index.get(m)
                if mi is not None:
                    neigh.append({"index": mi,
                                  "label": self.node_label.get(m, ""),
                                  "type": self.by_index[mi].obj_type})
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
            "references_out": ref_list(self.ref_out.get(oid, [])),
            "references_in": ref_list(self.ref_in.get(oid, [])),
            "plumbing": plumbing,
        }

    def search(self, query: str = "", type: Optional[str] = None,
               category: Optional[str] = None, limit: int = 50) -> list[dict]:
        q = normalize_key(query) if query else ""
        t = type.strip().lower() if type else None
        out = []
        for o in self.objects:
            if t and o.obj_type.strip().lower() != t:
                continue
            if category and o.category != category:
                continue
            if q and q not in normalize_key(o.display_label) and q not in o.obj_type.lower():
                continue
            out.append({"index": o.index, "type": o.obj_type,
                        "name": o.display_label, "category": o.category})
            if len(out) >= limit:
                break
        return out

    def list(self, category: Optional[str] = None, type: Optional[str] = None,
             limit: int = 100) -> list[dict]:
        return self.search(query="", type=type, category=category, limit=limit)

    def trace(self, index: int, direction: str = "both", depth: int = 2,
              edge: str = "both", limit: int = 50) -> dict:
        """BFS over the ref/node graph from `index`, capped by depth/limit."""
        o = self.by_index.get(index)
        if o is None:
            return {"root": None, "nodes": []}
        root_id = o.id
        visited = {root_id}
        result = []
        queue = deque([(root_id, 0)])
        while queue and len(result) < limit:
            cur_id, d = queue.popleft()
            if d >= depth:
                continue
            for neigh_id, kind, label, edir in self.adjacency.get(cur_id, []):
                if edge != "both" and kind != edge:
                    continue
                if direction != "both" and edir != "both" and edir != direction:
                    continue
                if neigh_id in visited:
                    continue
                visited.add(neigh_id)
                ni = self.id_to_index.get(neigh_id)
                if ni is None:
                    continue
                result.append({
                    "index": ni,
                    "type": self.by_index[ni].obj_type,
                    "name": self.node_label.get(neigh_id, ""),
                    "kind": kind,
                    "label": label,
                    "depth": d + 1,
                })
                queue.append((neigh_id, d + 1))
                if len(result) >= limit:
                    break
        return {"root": {"index": index, "type": o.obj_type, "name": o.display_label},
                "nodes": result}
