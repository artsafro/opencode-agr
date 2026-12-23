"""Site Kit 1.0.0. Local inputs and derived files only. No live scene or network calls."""

import base64, json, math, re, struct, zlib, zipfile
from collections import Counter, defaultdict
from pathlib import Path


def pdf_paths(data, page_id=None):
    objs = {}
    for m in re.finditer(rb"(\d+)\s+(\d+)\s+obj\b", data):
        num = int(m.group(1))
        start = m.end()
        e = data.find(b"endobj", start)
        objs[num] = data[start:e]

    def get_stream(body):
        i = body.find(b"stream")
        if i < 0:
            return None, body
        d = body[:i]
        s = i + 6
        if body[s : s + 2] == b"\r\n":
            s += 2
        elif body[s : s + 1] in (b"\n", b"\r"):
            s += 1
        e = body.rfind(b"endstream")
        raw = body[s:e] if e > s else body[s:]
        return raw, d

    def decode(d, raw):
        if raw is None:
            return None
        try:
            if b"ASCII85Decode" in d:
                t = raw.strip()
                if t.endswith(b"~>"):
                    t = t[:-2]
                raw = base64.a85decode(t)
            if b"FlateDecode" in d:
                raw = zlib.decompress(raw)
            return raw
        except Exception:
            return None

    pages = [b for b in objs.values() if re.search(rb"/Type\s*/Page\b", b)]
    if page_id is None:
        if len(pages) != 1:
            raise ValueError(
                "Choose page_object from " + str([i for i, b in objs.items() if b in pages])
            )
        page_body = pages[0]
    else:
        page_body = objs[page_id]
        if page_body not in pages:
            raise ValueError("Invalid page object")
    match = re.search(rb"/Contents\s*(\[[^\]]+\]|\d+\s+0\s+R)", page_body)
    if not match:
        raise ValueError("Unsupported PDF page")
    contents = [int(i) for i in re.findall(rb"(\d+)\s+0\s+R", match.group(1))]
    if len(contents) == 1 and b"stream" not in objs[contents[0]]:
        contents = [int(i) for i in re.findall(rb"(\d+)\s+0\s+R", objs[contents[0]])]
    chunks = []
    for num in contents:
        raw, d = get_stream(objs[num])
        dec = decode(d, raw)
        if dec is None:
            raise ValueError("Unsupported PDF encoding")
        if dec:
            chunks.append(dec.decode("latin-1", "replace"))
    content = "\n".join(chunks)

    # layer names
    prop_map = {}
    for num, body in objs.items():
        if re.search(rb"/Type\s*/OCG\b", body):
            nm = re.search(rb"/Name\s*(?:<([0-9A-Fa-f]+)>|\(([^)]*)\))", body)
            name = "?"
            if nm:
                if nm.group(1):
                    b = bytes.fromhex(nm.group(1).decode())
                    name = (
                        b[2:].decode("utf-16-be", "replace")
                        if b[:2] == b"\xfe\xff"
                        else b.decode("utf-8", "replace")
                    )
                else:
                    name = nm.group(2).decode("utf-8", "replace")
            prop_map[num] = name

    props = dict(
        (m.group(1).decode(), int(m.group(2)))
        for m in re.finditer(rb"/(oc\d+)\s+(\d+)\s+0\s+R", page_body)
    )
    ocname = {k: prop_map.get(v, "?%d" % v) for k, v in props.items()}

    tok_re = re.compile(
        r"""
        %[^\r\n]* |
        <<|>> |
        \[|\] |
        /[^\s\[\]<>(){}/%]* |
        \( (?: \\. | [^\\()] | \( (?: \\. | [^\\()] )* \) )* \) |
        <[0-9A-Fa-f\s]*> |
        [-+]?(?:\d+\.?\d*|\.\d+) |
        [A-Za-z*'"]+
    """,
        re.VERBOSE,
    )

    def tokenize(s):
        return [m.group(0) for m in tok_re.finditer(s)]

    toks = tokenize(content)

    def mul(a, b):
        a1, b1, c1, d1, e1, f1 = a
        a2, b2, c2, d2, e2, f2 = b
        return (
            a1 * a2 + c1 * b2,
            b1 * a2 + d1 * b2,
            a1 * c2 + c1 * d2,
            b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1,
            b1 * e2 + d1 * f2 + f1,
        )

    def apply(m, x, y):
        a, b, c, d, e, f = m
        return (a * x + c * y + e, b * x + d * y + f)

    def bezier(p0, p1, p2, p3, n=8):
        out = []
        for k in range(1, n + 1):
            t = k / float(n)
            mt = 1 - t
            x = mt**3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t**3 * p3[0]
            y = mt**3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t**3 * p3[1]
            out.append((x, y))
        return out

    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    stack = []
    layer_stack = []
    fill_col = (0, 0, 0)
    stroke_col = (0, 0, 0)
    line_width = 1.0
    paths = []
    cur_subpaths = []
    cur_pts = None  # transformed device points
    cur_u = None  # current point in user space
    cur_start_u = None

    def finish(closed=False):
        nonlocal cur_pts
        if cur_pts is not None and len(cur_pts) >= 2:
            pts = cur_pts
            if closed and pts[0] != pts[-1]:
                pts.append(pts[0])
            cur_subpaths.append({"pts": pts, "closed": bool(closed)})
        cur_pts = None

    num_re = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)$")
    argbuf = []
    op = None
    for t in toks:
        if t in ("[", "]", "<<", ">>"):
            continue
        if t.startswith("/") or t.startswith("(") or t.startswith("<") or num_re.match(t):
            argbuf.append(t)
        else:
            op = t

            def nums():
                return [float(x) for x in argbuf if num_re.match(x)]

            if op == "q":
                stack.append((ctm, fill_col, stroke_col, line_width))
            elif op == "Q":
                if stack:
                    ctm, fill_col, stroke_col, line_width = stack.pop()
            elif op == "cm":
                v = nums()
                if len(v) >= 6:
                    ctm = mul(ctm, tuple(v[:6]))
            elif op == "BDC":
                nm = ""
                for a in argbuf:
                    if a.startswith("/oc"):
                        nm = ocname.get(a[1:], a[1:])
                layer_stack.append(nm)
            elif op == "BMC":
                layer_stack.append(layer_stack[-1] if layer_stack else "0")
            elif op == "EMC":
                if layer_stack:
                    layer_stack.pop()
            elif op == "rg":
                v = nums()
                fill_col = tuple(round(x, 3) for x in v[:3]) if len(v) >= 3 else fill_col
            elif op == "RG":
                v = nums()
                stroke_col = tuple(round(x, 3) for x in v[:3]) if len(v) >= 3 else stroke_col
            elif op == "g":
                v = nums()
                fill_col = (v[0],) * 3 if v else fill_col
            elif op == "G":
                v = nums()
                stroke_col = (v[0],) * 3 if v else stroke_col
            elif op == "k":
                v = nums()
                if len(v) >= 4:
                    c, m_, y_, k_ = v[:4]
                    fill_col = (
                        round((1 - c) * (1 - k_), 3),
                        round((1 - m_) * (1 - k_), 3),
                        round((1 - y_) * (1 - k_), 3),
                    )
            elif op == "K":
                v = nums()
                if len(v) >= 4:
                    c, m_, y_, k_ = v[:4]
                    stroke_col = (
                        round((1 - c) * (1 - k_), 3),
                        round((1 - m_) * (1 - k_), 3),
                        round((1 - y_) * (1 - k_), 3),
                    )
            elif op == "w":
                v = nums()
                if v:
                    line_width = v[0]
            elif op == "m":
                v = nums()
                if len(v) >= 2:
                    finish(False)
                    cur_u = (v[-2], v[-1])
                    cur_start_u = cur_u
                    cur_pts = [apply(ctm, *cur_u)]
            elif op == "l":
                v = nums()
                if len(v) >= 2 and cur_pts is not None:
                    cur_u = (v[-2], v[-1])
                    cur_pts.append(apply(ctm, *cur_u))
            elif op == "c":
                v = nums()
                if len(v) >= 6 and cur_pts is not None:
                    p0 = cur_u
                    p1 = (v[0], v[1])
                    p2 = (v[2], v[3])
                    p3 = (v[4], v[5])
                    for q in bezier(p0, p1, p2, p3, 8):
                        cur_pts.append(apply(ctm, *q))
                    cur_u = p3
            elif op == "v":
                v = nums()
                if len(v) >= 4 and cur_pts is not None:
                    p0 = cur_u
                    p1 = cur_u
                    p2 = (v[0], v[1])
                    p3 = (v[2], v[3])
                    for q in bezier(p0, p1, p2, p3, 8):
                        cur_pts.append(apply(ctm, *q))
                    cur_u = p3
            elif op == "y":
                v = nums()
                if len(v) >= 4 and cur_pts is not None:
                    p0 = cur_u
                    p1 = (v[0], v[1])
                    p2 = (v[2], v[3])
                    p3 = p2
                    for q in bezier(p0, p1, p2, p3, 8):
                        cur_pts.append(apply(ctm, *q))
                    cur_u = p3
            elif op == "h":
                finish(True)
                cur_u = cur_start_u
            elif op == "re":
                v = nums()
                if len(v) >= 4:
                    finish(False)
                    x0, y0, w0, h0 = v[-4:]
                    pts = [
                        apply(ctm, x0, y0),
                        apply(ctm, x0 + w0, y0),
                        apply(ctm, x0 + w0, y0 + h0),
                        apply(ctm, x0, y0 + h0),
                        apply(ctm, x0, y0),
                    ]
                    cur_subpaths.append({"pts": pts, "closed": True})
                    cur_pts = None
            elif op in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"):
                close = op in ("s", "b", "b*")
                finish(close)
                if op != "n" and cur_subpaths:
                    # close open subpaths for fills
                    subs = cur_subpaths
                    if op in ("f", "F", "f*", "B", "B*", "b", "b*"):
                        for sp in subs:
                            if not sp["closed"] and len(sp["pts"]) > 2:
                                sp["closed"] = True
                                if sp["pts"][0] != sp["pts"][-1]:
                                    sp["pts"].append(sp["pts"][0])
                    paths.append(
                        {
                            "layer": layer_stack[-1] if layer_stack else "0",
                            "op": op,
                            "fill": list(fill_col),
                            "stroke": list(stroke_col),
                            "lw": line_width,
                            "subpaths": subs,
                        }
                    )
                cur_subpaths = []
                cur_pts = None
            argbuf = []

    # write JSON
    simple = []
    for p in paths:
        subs = []
        for sp in p["subpaths"]:
            subs.append([[round(x, 3), round(y, 3)] for (x, y) in sp["pts"]])
        simple.append(
            {
                "layer": p["layer"],
                "op": p["op"],
                "fill": p["fill"],
                "stroke": p["stroke"],
                "lw": round(p["lw"], 3),
                "subs": subs,
                "closed": [bool(s["closed"]) for s in p["subpaths"]],
            }
        )

    return simple


def fbx_meshes(data):
    ver = struct.unpack("<I", data[23:27])[0]

    if not data.startswith(b"Kaydara FBX Binary") or not 7000 <= ver < 7500:
        raise ValueError("Require binary FBX 7.0–7.4")

    def read_prop(d, pos):
        t = d[pos : pos + 1]
        pos += 1
        if t == b"Y":
            return struct.unpack("<h", d[pos : pos + 2])[0], pos + 2
        if t == b"C":
            return d[pos], pos + 1
        if t == b"I":
            return struct.unpack("<i", d[pos : pos + 4])[0], pos + 4
        if t == b"F":
            return struct.unpack("<f", d[pos : pos + 4])[0], pos + 4
        if t == b"D":
            return struct.unpack("<d", d[pos : pos + 8])[0], pos + 8
        if t == b"L":
            return struct.unpack("<q", d[pos : pos + 8])[0], pos + 8
        if t in (b"f", b"d", b"l", b"b", b"i"):
            alen, enc, clen = struct.unpack("<III", d[pos : pos + 12])
            pos += 12
            raw = d[pos : pos + clen]
            pos += clen
            if enc == 1:
                raw = zlib.decompress(raw)
            size = {b"f": 4, b"d": 8, b"l": 8, b"b": 1, b"i": 4}[t]
            codes = {b"f": "f", b"d": "d", b"l": "q", b"b": "B", b"i": "i"}[t]
            n = len(raw) // size
            return struct.unpack("<" + codes * n, raw[: size * n]), pos
        if t in (b"S", b"R"):
            n = struct.unpack("<I", d[pos : pos + 4])[0]
            pos += 4
            raw = d[pos : pos + n]
            pos += n
            return (raw.decode("utf-8", "ignore") if t == b"S" else raw), pos
        raise ValueError("unknown prop %r" % t)

    def read_node(d, pos):
        end, nprops, plen = struct.unpack("<III", d[pos : pos + 12])
        pos += 12
        if end == 0:
            return None, pos
        if end <= pos or end > len(d):
            raise ValueError("Malformed FBX node")
        nlen = d[pos]
        pos += 1
        name = d[pos : pos + nlen].decode("ascii", "ignore")
        pos += nlen
        props = []
        for _ in range(nprops):
            v, pos = read_prop(d, pos)
            props.append(v)
        children = []
        while pos < end:
            if d[pos : pos + 13] == b"\x00" * 13:
                pos += 13
                break
            ch, pos = read_node(d, pos)
            if ch is None:
                break
            children.append(ch)
        return (name, props, children), end

    pos = 27
    top = []
    while pos < len(data) - 20:
        n, pos = read_node(data, pos)
        if n is None:
            break
        top.append(n)
    objs = [n for n in top if n[0] == "Objects"][0]
    out_data = {}
    for o in objs[2]:
        if o[0] != "Geometry":
            continue
        nm = o[1][1]
        verts = None
        idx = None
        for c in o[2]:
            if c[0] == "Vertices":
                verts = c[1][0]
            if c[0] == "PolygonVertexIndex":
                idx = c[1][0]
        if verts is None or idx is None:
            continue
        V = [(verts[i], verts[i + 1], verts[i + 2]) for i in range(0, len(verts), 3)]
        polys = []
        cur = []
        for q in idx:
            if q < 0:
                cur.append(~q)
                polys.append(cur)
                cur = []
            else:
                cur.append(q)
        if nm in out_data:
            raise ValueError("Duplicate mesh name")
        out_data[nm] = {"verts": V, "polys": polys}

    return out_data


def dxf(paths, layer_alias, conv, out):
    ents = []
    used_layers = set()
    for p in paths:
        ly = p["layer"]
        if ly not in layer_alias:
            continue
        la = layer_alias[ly]
        for sp, closed in zip(p["subs"], p["closed"]):
            if len(sp) < 2:
                continue
            pts = [conv(x, y) for x, y in sp]
            # drop duplicate last point
            if (
                len(pts) > 2
                and abs(pts[0][0] - pts[-1][0]) < 1e-6
                and abs(pts[0][1] - pts[-1][1]) < 1e-6
            ):
                pts = pts[:-1]
            if len(pts) < 2:
                continue
            used_layers.add(la)
            cl = (
                1 if closed or len(pts) > 2 and p["op"] in ("f", "F", "f*", "B", "B*", "b", "b*") else 0
            )
            e = []
            e.append("0\nPOLYLINE\n8\n%s\n66\n1\n70\n%d\n10\n0.0\n20\n0.0\n30\n0.0\n" % (la, cl))
            for x, y in pts:
                e.append("0\nVERTEX\n8\n%s\n10\n%.4f\n20\n%.4f\n30\n0.0\n" % (la, x, y))
            e.append("0\nSEQEND\n8\n%s\n" % la)
            ents.append("".join(e))

    lines = []
    lines.append("0\nSECTION\n2\nHEADER\n9\n$ACADVER\n1\nAC1009\n0\nENDSEC\n")
    lines.append("0\nSECTION\n2\nTABLES\n")
    lines.append("0\nTABLE\n2\nLAYER\n70\n%d\n" % len(used_layers))
    for la in sorted(used_layers):
        lines.append("0\nLAYER\n2\n%s\n70\n0\n62\n7\n6\nCONTINUOUS\n" % la)
    lines.append("0\nENDTAB\n0\nENDSEC\n")
    lines.append("0\nSECTION\n2\nENTITIES\n")
    lines.extend(ents)
    lines.append("0\nENDSEC\n0\nEOF\n")
    if not ents:
        raise ValueError("No DXF layers matched")
    out.write_text("".join(lines), encoding="ascii")
    return len(ents)


def area2(pts):
    a = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        a += x1 * y2 - x2 * y1
    return a / 2.0


def earclip(pts):
    n = len(pts)
    if n < 3:
        return []
    idx = list(range(n))
    if area2(pts) < 0:
        idx.reverse()

    def is_ear(i0, i1, i2, idx):
        ax, ay = pts[idx[i0]]
        bx, by = pts[idx[i1]]
        cx, cy = pts[idx[i2]]
        cr = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if cr <= 1e-9:
            return False
        for k in range(len(idx)):
            if k in (i0, i1, i2):
                continue
            px, py = pts[idx[k]]
            if (
                px >= min(ax, bx, cx) - 1e-9
                and px <= max(ax, bx, cx) + 1e-9
                and py >= min(ay, by, cy) - 1e-9
                and py <= max(ay, by, cy) + 1e-9
            ):
                d1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
                d2 = (cx - bx) * (py - by) - (cy - by) * (px - bx)
                d3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx)
                if d1 >= -1e-9 and d2 >= -1e-9 and d3 >= -1e-9:
                    return False
        return True

    tris = []
    guard = 0
    while len(idx) > 3 and guard < 100000:
        guard += 1
        m = len(idx)
        found = False
        for k in range(m):
            i0, i1, i2 = (k - 1) % m, k, (k + 1) % m
            if is_ear(i0, i1, i2, idx):
                tris.append((idx[i0], idx[i1], idx[i2]))
                idx.pop(i1)
                found = True
                break
        if not found:
            raise ValueError("Cannot triangulate ring. Repair self-intersections or duplicate points.")
    if len(idx) == 3:
        tris.append((idx[0], idx[1], idx[2]))
    return tris


def poly_area(pts):
    a = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        a += x1 * y2 - x2 * y1
    return a / 2.0


def convex_hull(P):
    P = sorted(set((round(x, 3), round(y, 3)) for x, y in P))

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lo = []
    up = []
    for p in P:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    for p in reversed(P):
        while len(up) >= 2 and cross(up[-2], up[-1], p) <= 0:
            up.pop()
        up.append(p)
    return lo[:-1] + up[:-1]


def point_in_poly(x, y, poly):
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def from_fbx(M, cfg, arch2scene, site, stats):
    def get_mesh(substr):
        label = cfg.get("meshes", {}).get(substr, substr)
        hits = [v for k, v in M.items() if label.lower() in k.lower()]
        if len(hits) > 1:
            raise ValueError("Ambiguous mesh: " + label)
        if not hits:
            stats["missing_layers"].append(label)
        return hits[0] if hits else dict(verts=[], polys=[])

    layer_map = {
        "roads_residential": "roads_residential",
        "roads_service": "roads_service",
        "roads_track": "roads_track",
        "paths_footway": "paths_footway",
        "forest": "osm_forest",
        "vegetation": "osm_vegetation",
        "water": "osm_water",
    }
    arch_layers = {}
    for outname, key in layer_map.items():
        m = get_mesh(key)
        polys = []
        for p in m["polys"]:
            ring = [arch2scene(m["verts"][i][0], m["verts"][i][1]) for i in p]
            if abs(poly_area(ring)) < 0.2:
                continue
            polys.append([(round(x, 3), round(y, 3)) for x, y in ring])
        arch_layers[outname] = polys

    # ---------- buildings ----------
    bm = get_mesh("osm_buildings")
    V = bm["verts"]
    polys = bm["polys"]
    nv = len(V)
    parent = list(range(nv))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for p in polys:
        for i in range(1, len(p)):
            union(p[0], p[i])
    groups = defaultdict(list)
    for p in polys:
        groups[find(p[0])].append(p)

    houses = []
    skipped = 0
    for r, plist in groups.items():
        zs = [V[i][2] for p in plist for i in p]
        zmin, zmax = min(zs), max(zs)
        height = zmax - zmin
        # horizontal polygon at roof level with max area
        best = None
        for p in plist:
            pzs = [V[i][2] for i in p]
            if max(pzs) - min(pzs) > 0.05:
                continue
            if abs(max(pzs) - zmax) > 0.2:
                continue
            ring = [(V[i][0], V[i][1]) for i in p]
            a = abs(poly_area(ring))
            if best is None or a > best[0]:
                best = (a, ring)
        if best is None or best[0] < 4.0:  # m2
            skipped += 1
            continue
        # ensure CCW in arch coords
        ring_a = best[1]
        if poly_area(ring_a) < 0:
            ring_a = list(reversed(ring_a))
        ring_s = [arch2scene(x, y) for x, y in ring_a]
        if excluded(ring_s, site):
            skipped += 1
            continue
        if height < cfg.get("min_height", 2.2) or height > cfg.get("max_height", 1000):
            skipped += 1
            continue
        houses.append({"pts": [(round(x, 3), round(y, 3)) for x, y in ring_s], "h": round(height, 2)})

    # ---------- curbs from roads_residential ----------
    rm = get_mesh("roads_residential")
    RV = rm["verts"]
    RP = rm["polys"]
    edge_faces = defaultdict(list)
    for fi, p in enumerate(RP):
        for i in range(len(p)):
            a = p[i]
            b = p[(i + 1) % len(p)]
            edge_faces[(min(a, b), max(a, b))].append(fi)
    curbs = []
    CW = cfg.get("curb_width", 0.25)
    for (a, b), fl in edge_faces.items():
        if len(fl) != 1:
            continue
        fi = fl[0]
        p = RP[fi]
        ax, ay = RV[a][0], RV[a][1]
        bx, by = RV[b][0], RV[b][1]
        ex, ey = bx - ax, by - ay
        L = math.hypot(ex, ey)
        if CW <= 0 or L < 0.3:
            continue
        # face centroid
        fx = sum(RV[i][0] for i in p) / len(p)
        fy = sum(RV[i][1] for i in p) / len(p)
        mx, my = (ax + bx) / 2, (ay + by) / 2
        nx, ny = -ey / L, ex / L
        if (fx - mx) * nx + (fy - my) * ny < 0:
            nx, ny = -nx, -ny
        q = [(ax, ay), (bx, by), (bx + nx * CW, by + ny * CW), (ax + nx * CW, ay + ny * CW)]
        qs = [arch2scene(x, y) for x, y in q]
        curbs.append([(round(x, 3), round(y, 3)) for x, y in qs])

    stats["skipped_buildings"] = skipped
    return arch_layers, houses, curbs


def make_meshes(D, units):
    class MeshBuilder:
        def __init__(self):
            self.V = []
            self.F = []
            self.M = []

        def add_tri(self, a, b, c, z_cm, matid):
            # ensure CCW (normal up)
            cr = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            if abs(cr) < 1e-6:
                return
            if cr < 0:
                b, c = c, b
            i0 = len(self.V) + 1
            self.V.append((a[0] * units, a[1] * units, z_cm))
            self.V.append((b[0] * units, b[1] * units, z_cm))
            self.V.append((c[0] * units, c[1] * units, z_cm))
            self.F.append((i0, i0 + 1, i0 + 2))
            self.M.append(matid)

        def add_poly(self, ring, z_cm, matid):
            tris = earclip(ring)
            for i0, i1, i2 in tris:
                self.add_tri(ring[i0], ring[i1], ring[i2], z_cm, matid)

        def write_vars(self, f):
            f.write("local V = #(\n")
            f.write(",\n".join("[%.2f,%.2f,%.2f]" % v for v in self.V))
            f.write("\n)\nlocal F = #(\n")
            f.write(",\n".join("[%d,%d,%d]" % f_ for f_ in self.F))
            f.write("\n)\nlocal M = #(" + ",".join(str(m) for m in self.M) + ")\n")

    # ---------------- ground mesh ----------------
    G = MeshBuilder()
    zbase = -0.12 * units
    # base quad (2 tris) z -12 cm, ID 1
    br = D["base_ring"]
    G.add_tri(br[0], br[1], br[2], zbase, 1)
    G.add_tri(br[0], br[2], br[3], zbase, 1)
    layer_specs = [
        ("water", -10.0, 28),
        ("forest", -9.0, 5),
        ("vegetation", -8.5, 3),
        ("paths_footway", -6.0, 12),
        ("roads_track", -5.0, 6),
        ("roads_service", -4.8, 25),
        ("roads_residential", -4.6, 26),
    ]
    for lname, z, mid in layer_specs:
        for ring in D["arch_layers"].get(lname, []):
            G.add_poly(ring, z * units / 100, mid)
    # curbs last (above roads) z -3 cm, ID 27
    for ring in D["curbs"]:
        G.add_poly(ring, -0.03 * units, 27)

    H = MeshBuilder()

    # custom add for walls/roof with mat ids 1/2 and z from 0..h
    def add_wall_quad(a, b, h_cm, matid=1):
        # outward-facing quad a->b (CCW footprint): normal outward = (dy,-dx)
        a0 = (a[0] * units, a[1] * units, 0.0)
        b0 = (b[0] * units, b[1] * units, 0.0)
        b1 = (b[0] * units, b[1] * units, h_cm)
        a1 = (a[0] * units, a[1] * units, h_cm)
        i0 = len(H.V) + 1
        H.V += [a0, b0, b1, a1]
        H.F += [(i0, i0 + 1, i0 + 2), (i0, i0 + 2, i0 + 3)]
        H.M += [matid, matid]

    for h in D["houses"]:
        ring = h["pts"]
        if area2(ring) < 0:
            ring = list(reversed(ring))
        hcm = h["h"] * units
        n = len(ring)
        for i in range(n):
            add_wall_quad(ring[i], ring[(i + 1) % n], hcm, 1)
        tris = earclip(ring)
        for i0, i1, i2 in tris:
            a, b, c = ring[i0], ring[i1], ring[i2]
            cr = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            if cr < 0:
                b, c = c, b
            j = len(H.V) + 1
            H.V += [
                (a[0] * units, a[1] * units, hcm),
                (b[0] * units, b[1] * units, hcm),
                (c[0] * units, c[1] * units, hcm),
            ]
            H.F.append((j, j + 1, j + 2))
            H.M.append(2)

    return G, H


def transform(spec, stats, label):
    """Fit orientation-preserving 2D similarity or use a known job-specific map."""
    if isinstance(spec, dict):
        pairs = spec["pairs"]
        if len({tuple(p[:2]) for p in pairs}) < 3:
            raise ValueError("Use at least three checked pairs [u,v,x,y]")
        u, v, x, y = [sum(axis) / len(pairs) for axis in zip(*pairs)]
        rows = [(i - u, j - v, k - x, l - y) for i, j, k, l in pairs]
        denom = sum(i * i + j * j for i, j, k, l in rows)
        if denom <= 1e-10:
            raise ValueError("Coincident landmarks")
        a = sum(i * k + j * l for i, j, k, l in rows) / denom
        b = sum(i * l - j * k for i, j, k, l in rows) / denom
        err = math.sqrt(
            sum((i * a - j * b - k) ** 2 + (i * b + j * a - l) ** 2 for i, j, k, l in rows) / len(rows)
        )
        if not math.isfinite(err) or err > spec["tolerance_m"]:
            raise ValueError(f"{label} RMS {err:.3f} m exceeds tolerance")
        stats[label + "_rms_m"] = err
        spec = [math.hypot(a, b), math.degrees(math.atan2(b, a)), x - u * a + v * b, y - u * b - v * a]
    scale, degrees, tx, ty = spec
    if scale <= 0 or not all(map(math.isfinite, spec)):
        raise ValueError("Invalid transform")
    stats[label] = spec
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return lambda x, y: (x * scale * c - y * scale * s + tx, x * scale * s + y * scale * c + ty)


def excluded(ring, site):
    if not site:
        return False
    if any(point_in_poly(x, y, site) for x, y in ring) or any(
        point_in_poly(x, y, ring) for x, y in site
    ):
        return True

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    return any(
        cross(a, b, c) * cross(a, b, d) < 0 and cross(c, d, a) * cross(c, d, b) < 0
        for a, b in zip(ring, ring[1:] + ring[:1])
        for c, d in zip(site, site[1:] + site[:1])
    )


def geo_shapes(doc, cfg, convert, site, stats):
    layers = defaultdict(list)
    houses = []
    counts = Counter()
    if cfg.get("crs") == "local_m":
        project = lambda x, y: convert(x, y)
    elif cfg.get("crs") == "WGS84":
        lon, lat = cfg["origin_lon_lat"]

        def project(x, y):
            if max(abs(x - lon), abs(y - lat)) > 0.1:
                raise ValueError("Use a local projected source for larger areas")
            return convert((x - lon) * 111319.49 * math.cos(math.radians(lat)), (y - lat) * 111319.49)
    else:
        raise ValueError("Specify local_m or WGS84 and origin_lon_lat")
    for row in doc["features"]:
        shape = row.get("geometry") or {}
        tags = row.get("properties") or {}
        tags = tags.get("tags", tags)
        kind = shape.get("type")
        if kind not in ("Polygon", "MultiPolygon"):
            counts["unsupported_geometry"] += 1
            continue
        for poly in [shape["coordinates"]] if kind == "Polygon" else shape["coordinates"]:
            if len(poly) != 1:
                counts["polygon_with_holes"] += 1
                continue
            pts = [project(*p[:2]) for p in poly[0]]
            if pts and pts[0] == pts[-1]:
                pts.pop()
            if len(pts) < 3 or abs(area2(pts)) < 0.01:
                counts["degenerate"] += 1
                continue
            if tags.get("building") not in (None, "no", False):
                if excluded(pts, site):
                    counts["inside_site"] += 1
                    continue
                if tags.get("height") is not None:
                    h = float(str(tags["height"]).removesuffix("m").strip())
                elif tags.get("building:levels") is not None:
                    h = float(tags["building:levels"]) * cfg["level_m"]
                    counts["derived_height"] += 1
                else:
                    h = cfg["fallback_height_m"]
                    counts["assumed_height"] += 1
                if not 0 < h < 2000:
                    raise ValueError("Invalid height")
                houses.append(dict(pts=pts, h=h))
            elif tags.get("natural") == "water" or tags.get("water"):
                layers["water"].append(pts)
            elif tags.get("highway"):
                layers[
                    "paths_footway" if tags["highway"] in ("footway", "path") else "roads_residential"
                ].append(pts)
            elif tags.get("landuse") == "forest" or tags.get("natural") == "wood":
                layers["forest"].append(pts)
            elif tags.get("landuse") in ("grass", "meadow") or tags.get("leisure") == "park":
                layers["vegetation"].append(pts)
            else:
                counts["unknown_polygon"] += 1
    stats["geojson"] = dict(counts)
    return dict(layers), houses, []


def emit(out, name, builder, units):
    """Generate standalone MaxScript. Refuse existing names and mismatched units."""
    if not builder.F:
        return
    path = out / (name + ".ms")
    with path.open("x", encoding="utf8") as stream:
        stream.write(
            '(\nif abs ((units.decodeValue "1m") - %s) > 0.001 do throw "Check scene units"\n'
            % float(units)
        )
        stream.write('if (getNodeByName "%s") != undefined do throw "Node already exists"\n' % name)
        builder.write_vars(stream)
        stream.write("local mat = multiMaterial numsubs:%d\n" % max(builder.M))
        stream.write(
            "for i=1 to mat.numsubs do mat[i] = standardMaterial diffuse:(color (60+mod (i*53) 180) (50+mod (i*87) 190) (65+mod (i*113) 180))\n"
        )
        stream.write(
            'local obj = mesh name:"%s" vertices:V faces:F materialIDs:M\nobj.material = mat\n' % name
        )
        stream.write(
            "local uvw = UVWMap maptype:4 length:%s width:%s height:%s\naddModifier obj uvw\nupdate obj\n)\n"
            % ((float(units),) * 3)
        )


def build(root, cfg, out):
    """Use already named input files in the job inbox. Never overwrite a run."""
    root = Path(root).resolve(strict=True)

    def source(key, suffixes):
        rel = Path(cfg[key])
        if rel.anchor or len(rel.parts) != 1 or ":" in str(rel) or rel.suffix.lower() not in suffixes:
            raise ValueError("Use a basename inside inbox")
        path = root / "inbox" / rel
        if (
            not path.is_file()
            or path.resolve() != path
            or path.stat().st_nlink != 1
            or path.stat().st_size > 100_000_000
        ):
            raise ValueError("Invalid input")
        return path

    if not re.fullmatch("[A-Za-z0-9_-]{1,48}", out):
        raise ValueError("Invalid revision")
    target = root / "versions" / out
    if target.resolve() != target:
        raise ValueError("Unexpected link")
    target.mkdir(parents=True, exist_ok=False)

    def save(name, obj):
        (target / name).write_text(
            json.dumps(obj, ensure_ascii=False, allow_nan=False), encoding="utf8"
        )

    stats = {"missing_layers": []}
    save("parameters.json", cfg)
    survey = cfg.get("inspect", False)
    if "pdf" in cfg:
        paths = pdf_paths(source("pdf", {".pdf"}).read_bytes(), cfg.get("page_object"))
        stats["pdf_layers"] = dict(Counter(str(p["layer"]) for p in paths))
        if not survey:
            alias = cfg["layer_alias"]
            if not alias or not all(re.fullmatch("[A-Za-z0-9_-]{1,31}", a) for a in alias.values()):
                raise ValueError("Use ASCII DXF aliases")
            stats["polylines"] = dxf(
                paths,
                alias,
                transform(cfg["pdf_to_scene"], stats, "pdf_to_scene"),
                target / "vectors.dxf",
            )
    if "map" in cfg:
        path = source("map", {".zip", ".fbx", ".geojson", ".json"})
        isgeo = path.suffix.lower() in (".geojson", ".json")
        if isgeo:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
            stats["features"] = len(doc["features"])
        else:
            if path.suffix.lower() == ".zip":
                with zipfile.ZipFile(path) as z:
                    items = [
                        t
                        for t in z.infolist()
                        if t.filename.lower().endswith(".fbx")
                        and ("member" not in cfg or t.filename == cfg["member"])
                    ]
                    if len(items) != 1 or items[0].file_size > 100_000_000:
                        raise ValueError("Require a single FBX under 100MB, select member if needed")
                    raw = z.read(items[0])
            else:
                raw = path.read_bytes()
            meshes = fbx_meshes(raw)
            stats["meshes"] = {k.split("\x00")[0]: len(v["polys"]) for k, v in meshes.items()}
        if not survey:
            convert = transform(cfg["map_to_scene"], stats, "map_to_scene")
            site = cfg["site_m"]
            if not isinstance(site, list) or (site and (len(site) < 3 or abs(area2(site)) < 0.001)):
                raise ValueError("Provide site perimeter in scene metres or [] for no exclusion")
            layers, houses, curbs = (
                geo_shapes(doc, cfg, convert, site, stats)
                if isgeo
                else from_fbx(meshes, cfg, convert, site, stats)
            )
            if not houses and not any(layers.values()):
                raise ValueError("No supported geometry")
            x, y, X, Y = cfg["extent_m"]
            if x >= X or y >= Y:
                raise ValueError("Invalid scene extent")
            data = dict(
                arch_layers=layers,
                houses=houses,
                curbs=curbs,
                base_ring=[[x, y], [X, y], [X, Y], [x, Y]],
            )
            save("env_data.json", data)
            stats["houses"] = len(houses)
            stats["polygons"] = {k: len(v) for k, v in layers.items()}
            if cfg.get("maxscript"):
                units = float(cfg["units_per_m"])
                if not 0 < units <= 1e6:
                    raise ValueError("Check scene units")
                prefix = cfg.get("prefix", "ENV")
                if not re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,39}", prefix):
                    raise ValueError("Invalid node prefix")
                ground, buildings = make_meshes(data, units)
                emit(target, prefix + "_Ground", ground, units)
                emit(target, prefix + "_Houses", buildings, units)
                stats.update(ground_faces=len(ground.F), house_faces=len(buildings.F))
    if "pdf" not in cfg and "map" not in cfg:
        raise ValueError("Specify pdf or map")
    save("report.json", stats)
    return stats


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser()
    cli.add_argument("parameters", type=Path)
    cli.add_argument("revision")
    args = cli.parse_args()
    print(
        json.dumps(
            build(
                Path.cwd(), json.loads(args.parameters.read_text(encoding="utf-8-sig")), args.revision
            ),
            ensure_ascii=False,
        )
    )
