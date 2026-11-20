import math
from idfgraph.parser import parse_idf
from idfgraph.geometry import vertex_start, triangulate, build_geometry


def _obj(t, fields):
    return t + ",\n" + ",\n".join(fields[:-1] + [fields[-1] + ";"]) + "\n"


def _flat(verts):
    return [str(c) for v in verts for c in v]


SQ = [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)]


def _wall(name="W1", zone="Z1", verts=SQ, space=False):
    f = [name, "Wall", "C1", zone] + (["SP1"] if space else []) + \
        ["Outdoors", "", "SunExposed", "WindExposed", "autocalculate", str(len(verts))] + _flat(verts)
    return _obj("BuildingSurface:Detailed", f)


def _zone(name="Z1", north=0, origin=(0, 0, 0)):
    return _obj("Zone", [name, str(north), *map(str, origin), "1", "1"])


def _rules(coord):
    return _obj("GlobalGeometryRules", ["UpperLeftCorner", "CounterClockWise", coord])


def _win(name="Win1", parent="W1"):
    f = [name, "Window", "GC", parent, "", "autocalculate", "", "", "1", "4",
         *_flat([(0.2, 0, 0.2), (0.8, 0, 0.2), (0.8, 0, 0.8), (0.2, 0, 0.8)])]
    return _obj("FenestrationSurface:Detailed", f)


def _geo(text):
    return build_geometry(parse_idf(text))


def test_vertex_start_old_and_new_layout():
    o = parse_idf(_wall())[0]
    assert vertex_start(o.fields, (9, 10)) == 10
    o = parse_idf(_wall(space=True))[0]
    assert vertex_start(o.fields, (9, 10)) == 11


def test_relative_adds_zone_origin():
    g = _geo(_rules("Relative") + _zone(origin=(10, 0, 0)) + _wall())
    assert all(10 <= v[0] <= 11 for v in g["surfaces"][0]["verts"])
    g = _geo(_rules("World") + _zone(origin=(10, 0, 0)) + _wall())
    assert all(0 <= v[0] <= 1 for v in g["surfaces"][0]["verts"])


def test_relative_north_rotation():
    g = _geo(_rules("Relative") + _zone(north=90) + _wall(verts=[(1, 0, 0), (1, 0, 1), (2, 0, 1), (2, 0, 0)]))
    x, y, z = g["surfaces"][0]["verts"][0]
    assert abs(x) < 1e-9 and abs(y + 1) < 1e-9 and z == 0


def _area(vs, tris):
    s = 0.0
    for a, b, c in tris:
        u = [vs[b][i] - vs[a][i] for i in range(3)]
        w = [vs[c][i] - vs[a][i] for i in range(3)]
        n = (u[1]*w[2]-u[2]*w[1], u[2]*w[0]-u[0]*w[2], u[0]*w[1]-u[1]*w[0])
        s += 0.5 * math.sqrt(sum(x*x for x in n))
    return s


def test_triangulate_concave_area():
    vs = [(0, 0, 0), (2, 0, 0), (2, 1, 0), (1, 1, 0), (1, 2, 0), (0, 2, 0)]
    t = triangulate(vs)
    assert len(t) == 4 and abs(_area(vs, t) - 3.0) < 1e-9


def test_triangulate_degenerate():
    assert triangulate([(0, 0, 0), (1, 0, 0)]) == []
    assert triangulate([(0, 0, 0), (1, 0, 0), (2, 0, 0)]) == []


def test_bad_vertex_value_skipped():
    bad = _wall("BAD", verts=[("autocalculate", 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)])
    g = _geo(_zone() + bad + _wall("GOOD"))
    assert [s["name"] for s in g["surfaces"]] == ["GOOD"]


def test_fenestration_zone_from_parent():
    g = _geo(_zone("Z1") + _wall("W1", "Z1") + _win())
    assert [s["zone"] for s in g["surfaces"] if s["kind"] == "fenestration"] == ["Z1"]
    g = _geo(_zone("Z1") + _win(parent="nope"))
    assert g["surfaces"][0]["zone"] == "(unknown)"


def test_triangulate_keyhole():
    vs = [(0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0), (0, 0, 0),
          (1, 1, 0), (1, 2, 0), (2, 2, 0), (2, 1, 0), (1, 1, 0)]
    t = triangulate(vs)
    assert len(t) == len(vs) - 2 and all(0 <= i < len(vs) for tr in t for i in tr)


def test_blank_count_layout():
    s = _wall().replace("\n4,\n0,", "\n,\n0,", 1)
    o = parse_idf(s)[0]
    assert o.fields[9].value == "" and vertex_start(o.fields, (9, 10)) == 10
    assert len(_geo(_zone() + s)["surfaces"][0]["verts"]) == 4


def test_no_geometry():
    g = build_geometry([])
    assert g["bbox"] is None and g["surfaces"] == []


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
    print("ok")
