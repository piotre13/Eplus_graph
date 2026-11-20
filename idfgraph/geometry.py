"""Extract renderable surfaces (vertices + triangles) from parsed IDF objects."""
import math

from .parser import normalize_key

_SURF, _FEN = "buildingsurface:detailed", "fenestrationsurface:detailed"
_SHADE = ("shading:site:detailed", "shading:building:detailed")


def _int(s):
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f == int(f) else None


def vertex_start(fields, count_idx_candidates):
    """Index of the first vertex coordinate, or None if no candidate layout fits."""
    vals = [f.value for f in fields]
    for c in count_idx_candidates:
        if c >= len(vals):
            continue
        rest = len(vals) - (c + 1)
        trail = 1 if rest % 3 == 1 and not vals[-1].strip() else 0
        v = vals[c].strip().lower()
        if v in ("", "autocalculate"):  # count left for EnergyPlus to infer
            if (rest - trail) % 3 == 0 and rest - trail >= 9:
                return c + 1
            continue
        n = _int(v)
        if n is None or n < 3:
            continue
        if rest == 3 * n or (rest == 3 * n + 1 and trail):
            return c + 1
    return None


def triangulate(verts):
    """Ear-clip a planar polygon (3D points) into index triples; [] if degenerate."""
    n = len(verts)
    if n < 3:
        return []
    nx = ny = nz = 0.0  # Newell normal
    for i in range(n):
        a, b = verts[i], verts[(i + 1) % n]
        nx += (a[1] - b[1]) * (a[2] + b[2])
        ny += (a[2] - b[2]) * (a[0] + b[0])
        nz += (a[0] - b[0]) * (a[1] + b[1])
    mag = max(abs(nx), abs(ny), abs(nz))
    if mag < 1e-12:
        return []
    if mag == abs(nx):
        ax, sign = (1, 2), nx
    elif mag == abs(ny):
        ax, sign = (2, 0), ny
    else:
        ax, sign = (0, 1), nz
    p = [(v[ax[0]], v[ax[1]]) for v in verts]
    sign = 1 if sign > 0 else -1  # CCW in the projected plane when sign > 0

    def cross(o, a, b):
        return (a[0]-o[0])*(b[1]-o[1]) - (a[1]-o[1])*(b[0]-o[0])

    def inside(pt, a, b, c):
        if pt in (a, b, c):  # duplicate (bridge) vertices coincide with corners
            return False
        return (cross(a, b, pt) * sign >= 0 and cross(b, c, pt) * sign >= 0
                and cross(c, a, pt) * sign >= 0)

    idx, out = list(range(n)), []
    while len(idx) > 3:
        for k in range(len(idx)):
            i0, i1, i2 = idx[k-1], idx[k], idx[(k+1) % len(idx)]
            if cross(p[i0], p[i1], p[i2]) * sign <= 1e-12:
                continue  # reflex or collinear
            if any(inside(p[j], p[i0], p[i1], p[i2]) for j in idx if j not in (i0, i1, i2)):
                continue
            out.append((i0, i1, i2))
            idx.pop(k)
            break
        else:
            # shortcut: no ear (self-intersecting/keyhole), fan the rest; may overlap
            out += [(idx[0], idx[k], idx[k + 1]) for k in range(1, len(idx) - 1)]
            return out
    out.append(tuple(idx))
    return out


def _verts(o, cands):
    s = vertex_start(o.fields, cands)
    if s is None:
        return None, None
    try:
        raw = [f.value for f in o.fields[s:]]
        v = [float(x) for x in raw[:len(raw) // 3 * 3]]
    except ValueError:
        return None, None
    return [tuple(v[i:i + 3]) for i in range(0, len(v), 3)], s


def build_geometry(objects):
    rules = next((o for o in objects if o.obj_type.lower() == "globalgeometryrules"), None)
    coord = normalize_key(rules.fields[2].value) if rules and len(rules.fields) > 2 else "relative"
    relative = coord not in ("world", "absolute")

    zones = {}  # normalized name -> (north_deg, origin)
    for o in objects:
        if o.obj_type.lower() == "zone" and o.fields:
            try:
                f = [float(x.value or 0) for x in o.fields[1:5]]
                f += [0.0] * (4 - len(f))
            except ValueError:
                f = [0.0] * 4
            zones[normalize_key(o.fields[0].value)] = (f[0], tuple(f[1:4]))

    def place(vs, zone):
        if not relative or normalize_key(zone) not in zones:
            return vs
        north, (ox, oy, oz) = zones[normalize_key(zone)]
        a = math.radians(-north)  # E+ rotates clockwise by Relative North
        c, s = math.cos(a), math.sin(a)
        return [(x*c - y*s + ox, x*s + y*c + oy, z + oz) for x, y, z in vs]

    surf_zone = {}
    for o in objects:
        if o.obj_type.lower() == _SURF and len(o.fields) > 3:
            surf_zone[normalize_key(o.fields[0].value)] = o.fields[3].value.strip()

    surfaces = []
    for o in objects:
        t = o.obj_type.lower()
        if t not in (_SURF, _FEN) + _SHADE:
            continue
        vs, s = _verts(o, (9, 10) if t in (_SURF, _FEN) else (2,))
        if vs is None:
            continue
        f = [x.value.strip() for x in o.fields]
        bc = construction = ""
        if t == _SURF:
            kind, typ, zone = "surface", f[1], f[3]
            construction, bc = f[2], f[s - 1 - 5]
        elif t == _FEN:
            kind, typ = "fenestration", f[1]
            zone = surf_zone.get(normalize_key(f[3]), "(unknown)")
            construction = f[2]
        else:
            kind, typ, zone = "shading", "Shading", "(shading)"
        if kind != "shading":
            vs = place(vs, zone)
        surfaces.append({"index": o.index, "name": f[0], "kind": kind, "type": typ,
                         "zone": zone, "construction": construction, "bc": bc,
                         "verts": [list(v) for v in vs], "tris": [list(x) for x in triangulate(vs)]})

    pts = [v for s in surfaces for v in s["verts"]]
    bbox = [[min(p[i] for p in pts) for i in range(3)],
            [max(p[i] for p in pts) for i in range(3)]] if pts else None
    return {"zones": sorted({s["zone"] for s in surfaces}), "surfaces": surfaces, "bbox": bbox}
