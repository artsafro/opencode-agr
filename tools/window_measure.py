"""Measure rectangular frame profiles and insulating glass units from selected source meshes."""
import hashlib
import itertools
import json
import sys
from pathlib import Path

import numpy as np


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def components(triangles):
    vertices, indices = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
    parents = list(range(len(vertices)))

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for a, b, c in indices.reshape(-1, 3):
        parents[root(a)] = root(c)
        parents[root(b)] = root(c)
    groups = {}
    for index, point in enumerate(vertices):
        groups.setdefault(root(index), []).append(point)
    return (np.asarray(points) for points in groups.values())


def glass_units(triangles):
    units = []
    for points in components(triangles):
        if len(points) != 8:
            continue
        low, high = points.min(axis=0), points.max(axis=0)
        width, thickness, height = high - low
        if min(width, height) < 0.1 or not 0.002 <= thickness <= 0.08:
            continue
        corners = itertools.product(*zip(low, high))
        if set(corners) == set(map(tuple, points)):
            units.append((low, high))
    if not units:
        raise ValueError("No separate rectangular glazing solids found")
    return sorted(units, key=lambda pair: (pair[0][2], pair[0][0]))


def rim(planes, low, high):
    """Front/back profile faces touching each clear-light edge at midspan."""
    depth = planes[:, 0, 1]
    bounds, fronts, backs = [], [], []
    for axis, other in ((0, 2), (2, 0)):
        q, r = planes[:, :, axis], planes[:, :, other]
        qmin, qmax = q.min(axis=1), q.max(axis=1)
        mid = (low[other] + high[other]) / 2
        crosses = (r.min(axis=1) <= mid) & (r.max(axis=1) >= mid)
        for side in (0, 1):
            if side == 0:
                match = (qmax == low[axis]) & (qmin < qmax) & crosses
            else:
                match = (qmin == high[axis]) & (qmax > qmin) & crosses
            near = depth[match & (depth < low[1])]
            far = depth[match & (depth > high[1])]
            if not near.size or not far.size:
                raise ValueError("Glass edge has no measured frame face")
            front, back = near.max(), far.min()
            span = q[match & (depth == front)]
            bounds.append(span.min() if side == 0 else span.max())
            fronts.append(front)
            backs.append(back)
    if np.ptp(fronts) or np.ptp(backs):
        raise ValueError("Stepped or incomplete profile around one glass unit")
    return np.array(bounds)[[0, 2, 1, 3]], fronts[0], backs[0]


def rounded(value):
    return np.round(value, 6).tolist()


def profile(triangles):
    units = glass_units(triangles)
    planes = triangles[np.ptp(triangles[:, :, 1], axis=1) == 0]
    profiles = [rim(planes, lo, hi) for lo, hi in units]
    base_front = min(front for _, front, _ in profiles)
    base_back = min(back for _, front, back in profiles if front == base_front)
    lower = [i for i, (lo, _) in enumerate(units) if lo[2] == units[0][0][2]]
    if len(units) != 2 * len(lower):
        raise ValueError("Expected a measured upper and lower lite in each column")
    left = min(profiles[i][0][0] for i in lower)
    bottom = min(profiles[i][0][1] for i in lower)
    right = max(profiles[i][0][2] for i in lower)
    # Distinguish the primary frame header from the adjacent mounting trim.
    base = planes[planes[:, 0, 1] == base_front]
    top_edges = []
    for lo, hi in units[len(lower):]:
        mid = (lo[0] + hi[0]) / 2
        q, z = base[:, :, 0], base[:, :, 2]
        spans = base[(q.min(axis=1) <= mid) & (q.max(axis=1) >= mid) & (z.min(axis=1) >= hi[2])]
        if not len(spans):
            raise ValueError("Primary header absent above a glass unit")
        first = spans[:, :, 2].min(axis=1).min()
        top_edges.append(spans[spans[:, :, 2].min(axis=1) == first, :, 2].max())
    if np.ptp(top_edges):
        raise ValueError("Primary header is not level")
    top = top_edges[0]
    offset = np.array([left, bottom, left, bottom])
    panes = [np.r_[lo[[0, 2]], hi[[0, 2]]]-offset for lo, hi in units]
    sash_outer = [rounded(rect-offset) if front > base_front else None for rect, front, _ in profiles]
    face = panes[0][0]
    clearances = [panes[i+1][0] - panes[i][2] for i in lower[:-1]]
    for i in lower:
        above = [j for j in range(len(lower), len(units)) if panes[j][0] < panes[i][2] and panes[j][2] > panes[i][0]]
        if len(above) != 1:
            raise ValueError("Ambiguous upper light above a lower panel")
        j = above[0]
        clearances.append((sash_outer[j] or panes[j])[1] - panes[i][3])
    if np.ptp(clearances) > 0.001:
        raise ValueError("Nonuniform primary impost widths")
    return {
        "sash_count": len(lower), "width_m": rounded(right-left), "height_m": rounded(top-bottom),
        "panes_m": rounded(panes), "glass_depths_m": [rounded([lo[1]-base_front, hi[1]-base_front]) for lo, hi in units],
        "sash_outer_m": sash_outer,
        "sash_front_m": [rounded(front-base_front) if front > base_front else None for _, front, _ in profiles],
        "sash_depth_m": [rounded(back-front) if front > base_front else None for _, front, back in profiles],
        "frame_profile_m": {"face_m": rounded(face), "face_bottom_m": rounded(panes[0][1]),
                            "depth_m": rounded(base_back-base_front), "impost_m": rounded(np.median(clearances))},
    }, (left, base_front, bottom, right, top)


def measure(plan_path, evidence_path, mesh_path):
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    if sha(plan_path) != evidence["plan_sha256"]:
        raise ValueError("BodyPlan and measured openings do not match")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    with np.load(mesh_path, allow_pickle=False) as archive:
        triangles, indices, names = (archive[k] for k in ("triangles", "objects", "names"))
    name_index = {name: i for i, name in enumerate(names)}
    types, instances = {}, []
    for row in evidence["openings"]:
        ring = np.array(plan["rings"][row["ring"]]["xy"])
        sides = np.roll(ring, -1, axis=0) - ring
        lengths = np.linalg.norm(sides, axis=1)
        side = row["side"]
        u = sides[side]/lengths[side]
        n = np.array([-u[1], u[0]])
        a = ring[side] + u*(row["s0"] - lengths[:side].sum())
        name = row["window"]
        local = triangles[indices == name_index[name]].astype(float)
        local[:, :, :2] = (local[:, :, :2]-a) @ np.array([u, n]).T
        local[:, :, 2] -= row["bottom_m"]
        try:
            spec, (x, front, z, right, top) = profile(np.round(local, 3))
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from exc
        key = json.dumps(spec, sort_keys=True)
        type_id = "W-" + hashlib.sha256(key.encode()).hexdigest()[:8]
        placement = {
            "origin_xyz": rounded([*(a+u*x+n*front), row["bottom_m"]+z]),
            "tangent_xy": rounded(u), "inward_xy": rounded(n), "front_setback_m": rounded(front),
            "clearances_m": dict(zip(("left", "right", "bottom", "top"),
                rounded([x, row["s1"]-row["s0"]-right, z, row["top_m"]-row["bottom_m"]-top]))),
            "reveal_back_to_frame_m": rounded(front-row["reveal_m"]),
            "ring": row["ring"], "side": side, "s0": row["s0"], "s1": row["s1"],
        }
        item = types.setdefault(type_id, dict(spec, **placement, id=type_id, representative=name, instances=[]))
        item["instances"].append(name)
        item["count"] = len(item["instances"])
        instances.append(dict(placement, source_name=name, type_id=type_id))
    if not instances or len({i["source_name"] for i in instances}) != len(instances):
        raise ValueError("Empty selection or duplicate source window")
    return {"units": "metres", "measurement_resolution_m": 0.001, "source_sha256": evidence["source_sha256"],
            "selection_sha256": evidence["selection_sha256"], "plan_sha256": evidence["plan_sha256"],
            "geometry_sha256": sha(mesh_path), "types": list(types.values()), "instances": instances}


if __name__ == "__main__":
    plan_file, evidence_file, mesh_file, destination = map(Path, sys.argv[1:])
    result = measure(plan_file, evidence_file, mesh_file)
    with destination.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
