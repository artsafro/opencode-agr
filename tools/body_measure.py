"""Measure a single wall band and its rectangular openings for the AGR lattice builder."""
import json
import hashlib
import sys
from pathlib import Path

import numpy as np

# Precision of world-space metre coordinates after a Blender FBX import.
GRID = 0.0001
PLANE_TOL = 0.0006


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def groups(selection, wall_id="Walls", window_id="Windows"):
    packet = json.loads(selection.read_text(encoding="utf-8"))
    rows = {row["part"]: row["names"] for row in packet["groups"]}
    walls, windows = rows[wall_id], rows[window_id]
    if not walls or not windows or len(set(walls + windows)) != len(walls + windows):
        raise ValueError("Select disjoint named walls and window references")
    return walls, windows


def extract(selection, work, *group_ids):
    import bpy

    walls, windows = groups(selection, *group_ids)
    triangles = []
    indexes = []
    for i, name in enumerate(walls + windows):
        obj = bpy.context.scene.objects.get(name)
        if obj is None or obj.type != "MESH":
            raise ValueError(f"Missing selected mesh in the working scene: {name}")
        mesh = obj.data
        mesh.calc_loop_triangles()
        vertices = np.empty(3 * len(mesh.vertices), dtype=np.float32)
        mesh.vertices.foreach_get("co", vertices)
        indices = np.empty(3 * len(mesh.loop_triangles), dtype=np.int32)
        mesh.loop_triangles.foreach_get("vertices", indices)
        transform = np.array(obj.matrix_world)
        world = vertices.reshape(-1, 3) @ transform[:3, :3].T + transform[:3, 3]
        tris = world[indices].reshape(-1, 3, 3)
        if not len(tris) or not np.isfinite(tris).all():
            raise ValueError(f"Invalid world geometry: {name}")
        triangles.append(tris)
        indexes.extend([i] * len(tris))
    np.savez_compressed(work / "geometry.npz", triangles=np.concatenate(triangles),
                        objects=np.array(indexes), names=np.array(walls + windows))


def footprints(samples):
    import shapely as sh
    from shapely.geometry import Polygon

    faces = [Polygon(corners) for corners in samples]
    return sh.union_all([face for face in faces if face.area > GRID ** 2], grid_size=GRID)


def outer_ring(walls, z):
    from shapely.geometry.polygon import orient

    at_level = np.max(abs(walls[:, :, 2] - z), axis=1) < PLANE_TOL
    surface = footprints(walls[at_level, :, :2])
    if surface.geom_type != "Polygon" or surface.is_empty:
        raise ValueError(f"Wall caps at {z:.3f} m do not establish one connected floor outline")
    # Collapse submillimetre seams between coincident FBX layer boundaries.
    # An otherwise negligible seam may produce a long spur in the exterior ring.
    joined = surface.buffer(PLANE_TOL, join_style="mitre").buffer(-PLANE_TOL, join_style="mitre")
    outline = orient(joined.simplify(PLANE_TOL), sign=1).exterior
    vertices = []
    for p in outline.coords[:-1]:
        if not vertices or np.linalg.norm(np.subtract(vertices[-1], p)) > PLANE_TOL:
            vertices.append(p)
    if np.linalg.norm(np.subtract(vertices[0], vertices[-1])) <= PLANE_TOL:
        vertices.pop()
    return np.array(vertices)


def face_depth(stations, inward, on_face, low, high):
    """Continuous inward depth from the facade surface along one opening face."""
    from shapely.geometry import LineString

    face = footprints(np.stack((stations[on_face], inward[on_face]), axis=-1))
    depths = []
    for fraction in (0.15, 0.5, 0.85):
        x = low + (high - low) * fraction
        cut = face.intersection(LineString([(x, -0.001), (x, 1)]))
        pieces = getattr(cut, "geoms", [cut])
        on_face = [g for g in pieces if not g.is_empty and g.geom_type == "LineString"
                   and abs(g.bounds[1]) <= PLANE_TOL]
        if len(on_face) != 1:
            raise ValueError("Exterior opening face has missing or ambiguous depth evidence")
        depths.append(on_face[0].bounds[3])
    if min(depths) <= PLANE_TOL or max(depths) >= 1 or np.ptp(depths) > PLANE_TOL:
        raise ValueError(f"Variable/unsupported opening face depth: {depths}")
    return round(float(np.median(depths)), 4)


def head_interval(along, inward, head_faces, left, right, depth):
    """Physical jambs behind a possible projecting cladding return at a ring corner."""
    from shapely.geometry import LineString

    head = footprints(np.stack((along[head_faces], inward[head_faces]), axis=-1))
    ymin = depth / 2
    xmin, _, xmax, _ = head.bounds
    cut = head.intersection(LineString([(xmin - 1, ymin), (xmax + 1, ymin)]))
    pieces = getattr(cut, "geoms", [cut])
    runs = [g.bounds for g in pieces if not g.is_empty and g.geom_type == "LineString"
            and g.bounds[0] <= left + PLANE_TOL and g.bounds[2] >= right - PLANE_TOL]
    if len(runs) != 1:
        raise ValueError("Cannot recover a unique pair of physical jambs from the measured head")
    return runs[0][0], runs[0][2]


def measure(selection, work, *group_ids):
    import shapely as sh
    from shapely.geometry import LineString, Polygon, box

    wall_names, window_names = groups(selection, *group_ids)
    with np.load(work / "geometry.npz") as mesh:
        if mesh["names"].tolist() != wall_names + window_names:
            raise ValueError("Measurement geometry differs from the selected objects")
        triangles, labels = mesh["triangles"].astype(np.float64), mesh["objects"]
    wall_selection = labels < len(wall_names)
    walls, wall_ids = triangles[wall_selection], labels[wall_selection]
    z0, z1 = (round(float(value), 4) for value in (walls[:, :, 2].min(), walls[:, :, 2].max()))
    ring = outer_ring(walls, z0)
    base = Polygon(ring)
    top = Polygon(outer_ring(walls, z1))
    cap_distance = base.exterior.hausdorff_distance(top.exterior)
    if not base.is_valid or not top.is_valid or cap_distance > 0.001:
        raise ValueError("Wall-band outlines vary between top and base; a single extruded band is unsupported")
    sides = np.roll(ring, -1, axis=0) - ring
    lengths = np.linalg.norm(sides, axis=1)
    tangent = sides / lengths[:, None]
    normals = np.column_stack((-tangent[:, 1], tangent[:, 0]))
    stations = np.r_[0.0, lengths.cumsum()]
    # Find voids in actual vertical wall faces and then associate them to references.
    # Names, nominal sash labels and the FBX window bounding boxes do not set aperture dimensions.
    hints = []
    for wi, name in enumerate(window_names, start=len(wall_names)):
        vertices = triangles[labels == wi].reshape(-1, 3)
        hints.append((vertices.min(axis=0) + vertices.max(axis=0)) / 2)
    hints = np.array(hints)
    assigned = set()
    openings = []
    for i, (a, u, n, length) in enumerate(zip(ring, tangent, normals, lengths)):
        local = walls[:, :, :2] - a
        along, inward = local @ u, local @ n
        on_side = ((abs(inward).max(axis=1) <= PLANE_TOL) & (along.max(axis=1) > -PLANE_TOL)
                   & (along.min(axis=1) < length + PLANE_TOL))
        surface = footprints(np.stack((along[on_side], walls[on_side, :, 2]), axis=-1))
        panel = box(0, z0, length, z1)
        for gap in sh.get_parts(panel.difference(surface)):
            if gap.geom_type != "Polygon" or gap.is_empty:
                continue
            left, bottom, right, head = gap.bounds
            # An enclosed front-face aperture has a distinct sill and head.
            # Curved faceted sides may have no coplanar face; inspect those in sections below.
            if bottom <= z0 + PLANE_TOL or head >= z1 - PLANE_TOL:
                continue
            if min(right - left, head - bottom) < 4 * PLANE_TOL or gap.area <= PLANE_TOL * gap.length:
                continue
            if box(*gap.bounds).area - gap.area > PLANE_TOL * gap.length:
                raise ValueError(f"Side {i}: non-rectangular wall opening requires a different plan")
            hint_uv = hints[:, :2] - a
            candidates = np.flatnonzero((hint_uv @ u > left) & (hint_uv @ u < right)
                                        & (abs(hint_uv @ n) < 1) & (hints[:, 2] > bottom)
                                        & (hints[:, 2] < head))
            if len(candidates) != 1 or int(candidates[0]) in assigned:
                raise ValueError(f"Side {i}: no unique source window matches the measured opening")
            wi = int(candidates[0])
            assigned.add(wi)
            # Keep local provenance, excluding other coplanar walls along the same infinite plane.
            touches = on_side & (along.max(axis=1) >= left - PLANE_TOL) & (
                along.min(axis=1) <= right + PLANE_TOL)
            heights = walls[:, :, 2]
            depths = {}
            for key, level in (("head", head), ("sill", bottom)):
                aligned = abs(heights - level).max(axis=1) < PLANE_TOL
                depths[key] = face_depth(along, inward, aligned, left, right)
            head_faces = abs(heights - head).max(axis=1) < PLANE_TOL
            physical_left, physical_right = head_interval(along, inward, head_faces, left, right, depths["head"])
            shifts = [round(left - physical_left, 4), round(physical_right - right, 4)]
            for key, jamb in (("left_jamb", physical_left), ("right_jamb", physical_right)):
                aligned = abs(along - jamb).max(axis=1) < PLANE_TOL
                depths[key] = face_depth(heights, inward, aligned, bottom, head)
            # Accept an obscured part only when an actual source wall projects
            # outwards at that end of this contour side across the full aperture.
            for delta, jamb, end in zip(shifts, (left, right), (0, length)):
                if abs(delta) > PLANE_TOL:
                    if delta <= 0 or abs(end - jamb) > PLANE_TOL:
                        raise ValueError("Unexplained difference between outer aperture and interior jamb")
                    mask = abs(along - jamb).max(axis=1) < PLANE_TOL
                    face_depth(heights, -inward, mask, bottom, head)
            openings.append({
                "window": window_names[wi], "ring": 0, "side": i,
                "s0": round(float(stations[i] + left), 6), "s1": round(float(stations[i] + right), 6),
                "bottom_m": round(bottom, 4), "top_m": round(head, 4),
                "reveal_m": min(depths.values()), "source_face_depths_m": depths,
                "source_head_width_m": round(physical_right - physical_left, 4),
                "screened_by_return_m": shifts,
                "wall_faces_from": [wall_names[j] for j in np.unique(wall_ids[touches])],
            })
    if len(openings) != len(window_names):
        raise ValueError(f"Unmatched openings: {[name for i, name in enumerate(window_names) if i not in assigned]}")
    openings.sort(key=lambda row: row["s0"])
    # Mid-side samples of the actual source at representative heights check the envelope between caps.
    # Missing support at the middle of an actual cut is intentional.
    global_bottom = min(row["bottom_m"] for row in openings)
    global_head = max(row["top_m"] for row in openings)
    sections = []
    for z in ((z0 + global_bottom) / 2, (global_bottom + global_head) / 2, (global_head + z1) / 2):
        segments = []
        sliced = walls[(walls[:, :, 2].min(axis=1) < z) & (walls[:, :, 2].max(axis=1) > z)]
        for tri in sliced:
            pts = []
            for v, w in zip(tri, np.roll(tri, -1, axis=0)):
                if (v[2] <= z < w[2]) or (w[2] <= z < v[2]):
                    pts.append(v[:2] + (w[:2] - v[:2]) * ((z - v[2]) / (w[2] - v[2])))
            if len(pts) == 2 and np.linalg.norm(pts[1] - pts[0]) > GRID / 10:
                segments.append(LineString(pts))
        cross = sh.multilinestrings(segments)
        mids = stations[:-1] + lengths / 2
        solid = np.ones(len(mids), dtype=bool)
        for item in openings:
            if item["bottom_m"] < z < item["top_m"]:
                solid &= (mids < item["s0"]) | (mids > item["s1"])
        errors = sh.distance(sh.points((ring + sides / 2)[solid]), cross)
        if not np.isfinite(errors).all() or errors.max() > 0.005:
            raise ValueError(f"Outer ring differs from measured wall section at {z:.3f} m ({errors.max():.4f} m)")
        sections.append({"height_m": z, "tested_side_midpoints": int(solid.sum()),
                         "max_source_edge_distance_m": round(float(errors.max()), 6)})
    levels = sorted({z0} | {row[key] for row in openings for key in ("bottom_m", "top_m")})
    plan = {"z0": z0, "step": round(z1-z0, 4), "floors": 1,
            "materials": {"WALL_A": [0.55, 0.6, 0.66]},
            "loops": [round(value-z0, 4) for value in levels],
            "rings": [{"xy": ring.tolist(), "cuts": [row[k] for row in openings for k in ("s0", "s1")]}],
            "windows": [[0, row["s0"], row["s1"], levels.index(row["bottom_m"]), levels.index(row["top_m"]),
                         row["reveal_m"]] for row in openings]}
    plan_file = work / "BodyPlan.json"
    save_json(plan_file, plan)
    packet = json.loads(selection.read_text(encoding="utf-8"))
    report = {"source_sha256": packet["source_sha256"],
              "selection_sha256": hashlib.sha256(selection.read_bytes()).hexdigest(),
              "plan_sha256": hashlib.sha256(plan_file.read_bytes()).hexdigest(),
              "working_scene": "world-space triangles of selected walls and window references",
              "wall_objects": len(wall_names), "ring_vertices": len(ring),
              "floor_bottom_m": z0, "floor_top_m": z1, "perimeter_m": round(float(stations[-1]), 5),
              "cap_hausdorff_m": float(cap_distance), "source_section_checks": sections,
              "scope": "External facade and visible rectangular apertures to the first reveal step. "
                       "Screened jamb shifts are recorded per opening; the lattice uses the visible width. "
                       "Inner rebates, backs of wall layers, slabs, decor and windows are excluded.",
              "openings": openings}
    save_json(work / "measurements.json", report)


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    action, selection_path, out_path, *group_ids = args
    if len(group_ids) not in (0, 2):
        raise SystemExit("Provide both the wall and window part IDs")
    if action == "extract":
        extract(Path(selection_path), Path(out_path), *group_ids)
    elif action == "measure":
        measure(Path(selection_path), Path(out_path), *group_ids)
    else:
        raise SystemExit(f"Unknown operation: {action}")
