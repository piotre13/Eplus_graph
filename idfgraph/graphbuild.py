"""Build a graph (nodes + edges) from parsed IDF objects.

Two edge layers:
  A) "ref"  — a field value equals another object's Name. Directed
              edge: source object -> referenced (defining) object.
  B) "node" — a field value that is NOT a defined object Name but is
              shared between multiple objects (typically an EnergyPlus
              *system node name*: one component's outlet == the next
              component's inlet). These reveal HVAC/plant plumbing.
              Represented via a synthetic "Connection" node to avoid
              dense cliques.

Name matching is case-insensitive (EnergyPlus semantics).
"""

from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Optional

from .parser import IDFObject, normalize_key, _is_number
from .categories import categorize
from .idd import IDDInfo


# Common EnergyPlus enum/keyword values that are NOT references. The
# degree cap (below) catches the rest, but stoplisting the obvious ones
# keeps the graph cleaner.
_ENUM_STOPLIST = {
    "yes", "no", "autosize", "autocalculate", "on", "off", "none",
    "true", "false", "always", "alwayson", "alwaysoff",
    "temperature", "fraction", "any number", "anynumber", "dimensionless",
    "smooth", "linear", "constant", "average", "sum", "usewatherfile",
    "useweatherfile", "control", "general", "comfort", "heating", "cooling",
    "flow/zone", "flow/person", "flow/area", "sensible", "latent", "total",
    "watt", "watts", "delta", "actuator", "sensor", "output", "input",
}

# Object types whose first field is data, NOT a reference name. Registering
# their first field as a "name" creates false-positive edges (heuristic mode
# only; IDD mode uses the schema's name field instead). Matched by prefix.
_UNNAMED_TYPE_PREFIXES = (
    "version", "simulationcontrol", "timestep", "globalgeometryrules",
    "shadowcalculation", "surfaceconvectionalgorithm", "heatbalancealgorithm",
    "heatbalancesettings", "convergencelimits", "outputcontrol", "output:",
    "runperiodcontrol", "site:groundtemperature", "site:groundreflectance",
    "sizing:parameters", "zoneairheatbalancealgorithm",
    "zoneaircontaminantbalance", "zonecapacitancemultiplier",
    "geometrytransform", "compliance:", "currencytype",
)


def _is_unnamed_type(obj_type: str) -> bool:
    t = obj_type.strip().lower()
    return any(t.startswith(p) for p in _UNNAMED_TYPE_PREFIXES)


@dataclass
class GraphNode:
    id: str
    label: str
    category: str
    obj_index: Optional[int]   # None for synthetic Connection nodes
    obj_type: str
    degree: int = 0


@dataclass
class GraphEdge:
    source: str
    target: str
    kind: str          # "ref" or "node"
    label: str = ""    # the shared value / connection name (for "node")


@dataclass
class IDFGraph:
    nodes: list[GraphNode] = dc_field(default_factory=list)
    edges: list[GraphEdge] = dc_field(default_factory=list)
    category_counts: dict[str, int] = dc_field(default_factory=dict)
    suppressed_hubs: list[tuple[str, int]] = dc_field(default_factory=list)
    # value -> list of object ids that share it (plumbing groups), for the
    # detail panel. Every object here is a real IDF object.
    shared_groups: list[tuple[str, list[str]]] = dc_field(default_factory=list)


def build_graph(objects: list[IDFObject], plumbing_max_owners: int = 10,
                idd: IDDInfo | None = None) -> IDFGraph:
    use_idd = bool(idd and idd.loaded)

    # Assign categories.
    for o in objects:
        o.category = categorize(o.obj_type)

    def name_of(o: IDFObject) -> str | None:
        """The field value that defines this object's reference name."""
        if use_idd:
            ni = idd.name_field.get(o.obj_type.lower())
            if ni is None:
                return None
            if ni < len(o.fields):
                v = o.fields[ni].value.strip()
                return v or None
            return None
        return o.name

    # --- Name registry: normalized name -> object id -----------------------
    name_to_id: dict[str, str] = {}
    for o in objects:
        # In heuristic mode, skip object types whose first field is not a name.
        if not use_idd and _is_unnamed_type(o.obj_type):
            continue
        n = name_of(o)
        if not n or _is_number(n):
            continue
        key = normalize_key(n)
        # Enum/keyword first fields are not real names (heuristic mode).
        if not use_idd and key in _ENUM_STOPLIST:
            continue
        # First definition wins; duplicates are unusual in valid IDF.
        name_to_id.setdefault(key, o.id)

    # --- Object nodes ------------------------------------------------------
    nodes: dict[str, GraphNode] = {}
    for o in objects:
        nodes[o.id] = GraphNode(
            id=o.id,
            label=o.display_label,
            category=o.category,
            obj_index=o.index,
            obj_type=o.obj_type,
        )

    edges: list[GraphEdge] = []
    seen_ref: set[tuple[str, str]] = set()

    # --- Layer A: reference edges -----------------------------------------
    # value index for layer B at the same time.
    value_index: dict[str, list[tuple[str, str]]] = {}  # key -> [(obj_id, raw)]
    for o in objects:
        ref_positions = idd.ref_fields.get(o.obj_type.lower()) if use_idd else None
        own_name_pos = (idd.name_field.get(o.obj_type.lower()) if use_idd else 0)
        for pos, f in enumerate(o.fields):
            v = f.value.strip()
            if not v or pos == own_name_pos:
                # The name-defining field is a definition, not a reference.
                continue
            if _is_number(v):
                continue
            key = normalize_key(v)
            tgt = name_to_id.get(key)
            # In IDD mode, only fields declared as object references count
            # toward layer-A edges (precise). Otherwise any name match does.
            is_ref_field = (ref_positions is None) or (pos in ref_positions)
            if tgt and tgt != o.id and is_ref_field:
                pair = (o.id, tgt)
                if pair not in seen_ref:
                    seen_ref.add(pair)
                    edges.append(GraphEdge(source=o.id, target=tgt, kind="ref",
                                           label=v))
            elif key not in name_to_id and key not in _ENUM_STOPLIST and len(key) >= 3:
                value_index.setdefault(key, []).append((o.id, v))

    # --- Layer B: plumbing edges directly between the real objects that ----
    # share a system node name. No synthetic nodes: every node maps to a
    # real IDF object. Objects sharing a value form a clique (an EnergyPlus
    # node usually joins exactly 2 components -> 1 edge).
    suppressed: list[tuple[str, int]] = []
    shared_groups: list[tuple[str, list[str]]] = []
    pair_labels: dict[frozenset, set[str]] = {}
    for key, occ in value_index.items():
        owners = sorted({oid for oid, _ in occ})
        if len(owners) < 2:
            continue
        display = occ[0][1]
        if len(owners) > plumbing_max_owners:
            # Likely a missed enum/keyword (e.g. "Surface"); skip the hairball.
            suppressed.append((display, len(owners)))
            continue
        shared_groups.append((display, owners))
        for i in range(len(owners)):
            for j in range(i + 1, len(owners)):
                pair_labels.setdefault(frozenset((owners[i], owners[j])),
                                       set()).add(display)
    for pair, labels in pair_labels.items():
        a, b = tuple(pair)
        edges.append(GraphEdge(source=a, target=b, kind="node",
                               label="; ".join(sorted(labels))))

    # --- Degree + category counts -----------------------------------------
    deg: dict[str, int] = {}
    for e in edges:
        deg[e.source] = deg.get(e.source, 0) + 1
        deg[e.target] = deg.get(e.target, 0) + 1
    cat_counts: dict[str, int] = {}
    node_list = []
    for n in nodes.values():
        n.degree = deg.get(n.id, 0)
        cat_counts[n.category] = cat_counts.get(n.category, 0) + 1
        node_list.append(n)

    return IDFGraph(
        nodes=node_list,
        edges=edges,
        category_counts=cat_counts,
        suppressed_hubs=sorted(suppressed, key=lambda x: -x[1])[:50],
        shared_groups=shared_groups,
    )
