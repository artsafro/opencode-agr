"""Assemble a new Blender wall-floor version using the reviewed source mesh instances."""
import hashlib
import json
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from body_readback import camera, read_geometry, setup
from mathutils.bvhtree import BVHTree


def load(path):
    bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False)
    bpy.context.view_layer.update()
    return bpy.context.scene


def vertex_array(obj):
    xyz = np.empty(3 * len(obj.data.vertices), dtype=np.float32)
    obj.data.vertices.foreach_get("co", xyz)
    return xyz.reshape(-1, 3)


def world_vertices(obj):
    mat = np.asarray(obj.matrix_world)
    return vertex_array(obj) @ mat[:3, :3].T + mat[:3, 3]


def mesh_digest(obj):
    mesh = obj.data
    h = hashlib.sha256(vertex_array(obj).tobytes())
    for domain, attribute, dtype in (
        (mesh.loops, "vertex_index", np.int32),
        (mesh.polygons, "loop_total", np.int32),
        (mesh.polygons, "material_index", np.int32),
        (mesh.polygons, "use_smooth", np.bool_),
    ):
        values = np.empty(len(domain), dtype=dtype)
        domain.foreach_get(attribute, values)
        h.update(values.tobytes())
    for layer in mesh.uv_layers:
        uv = np.empty(2 * len(mesh.loops), dtype=np.float32)
        layer.uv.foreach_get("vector", uv)
        h.update(layer.name.encode())
        h.update(uv.tobytes())
    slots = [(slot.link, slot.material.name if slot.material else None) for slot in obj.material_slots]
    h.update(json.dumps(slots, ensure_ascii=False).encode())
    return h.hexdigest()


def snapshot(scene):
    return {o.name: (o.type, o.parent.name if o.parent else None,
                     tuple(tuple(r) for r in o.matrix_world),
                     mesh_digest(o) if o.type == "MESH" else None)
            for o in scene.objects}


def prepare_review(scene, walls, strips, detail):
    # These display overrides apply only in memory and only after the version is saved.
    setup(scene)
    for collection in bpy.data.collections:
        collection.hide_render = False
    for obj in scene.objects:
        obj.hide_render = obj.name not in walls and obj.name not in strips
        if not obj.hide_render:
            obj.color = ((1, .28, .035, 1) if obj.name == detail else
                         (.1, .70, .30, 1) if obj.name in strips else (.57, .65, .69, 1))


def check_clearances(scene, names, datums):
    """At each source section, compare the rearmost strip point to the new body's facing surface."""
    if set(names) != set(datums):
        raise ValueError("Clearance datums must cover exactly the approved strips")
    verts, faces = read_geometry([scene.objects["SM_Body_Main"]])
    body = BVHTree.FromPolygons(verts, faces)
    result = {}
    for name in names:
        ob = scene.objects[name]
        xyz = world_vertices(ob)
        edges = np.array([edge.vertices[:] for edge in ob.data.edges])
        a, b = xyz[edges[:, 0]], xyz[edges[:, 1]]
        sections = []
        for datum in datums[name]:
            z = datum["z_m"]
            normal = Vector((*datum["normal_xy"], 0)).normalized()
            if normal.length < .99:
                raise ValueError("Invalid section normal")
            mask = ((a[:, 2] <= z) & (b[:, 2] > z)) | ((b[:, 2] <= z) & (a[:, 2] > z))
            if not mask.any():
                raise ValueError(f"No source strip in named section: {name}, {z}")
            lo, hi = a[mask], b[mask]
            cut = lo + (hi-lo) * ((z-lo[:, 2])/(hi[:, 2]-lo[:, 2]))[:, None]
            depths = cut @ np.array(normal)
            rear = Vector(cut[np.abs(depths-depths.min()) < 1e-6].mean(axis=0))
            src = float(datum["back_mm"])
            point, face_normal, _, _ = body.ray_cast(rear + normal * .35, -normal,
                                                      .35 + src / 1000 + .50)
            rec = dict(z_m=z, source_gap_mm=src)
            if point is None or normal.dot(face_normal) < .98:
                rec["status"] = "no_matching_body_face"
            else:
                gap = (rear - point).dot(normal) * 1000
                rec.update(body_gap_mm=gap, delta_mm=gap-src,
                           status="match" if abs(gap-src) <= .6 else "different")
            sections.append(rec)
        if not sections:
            raise ValueError("Missing source section")
        result[name] = sections
    return result


def run(base, source, packet, out):
    req = json.loads(packet.read_text(encoding="utf-8-sig"))
    names, detail = req["names"], req["detail"]
    if len(names) != 36 or len(set(names)) != 36 or detail not in names:
        raise ValueError("Expected the 36 approved unique source names and one included detail")
    if out.exists() or base.samefile(source):
        raise ValueError("Expected distinct inputs and a new output directory")
    out.mkdir()
    normal = Vector((*req["normal_xy"], 0)).normalized()
    if normal.length < .99:
        raise ValueError("Missing source facade normal")
    tangent = Vector((-normal.y, normal.x, 0))
    close_dir = normal + .32 * tangent + Vector((0, 0, .12))
    scene = load(source)
    objects = [scene.objects[name] for name in names]
    if any(o.type != "MESH" or o.modifiers or o.constraints or o.animation_data for o in objects):
        raise ValueError("Selected objects require a different evaluated-mesh transfer")
    source_xyz = {o.name: world_vertices(o) for o in objects}
    digests = {o.name: mesh_digest(o) for o in objects}
    points = source_xyz[detail]
    target = Vector((points.min(axis=0) + points.max(axis=0)) / 2)
    width = max(4.25, float(np.ptp(points[:, 2])) * 2.1)
    context = set(req["context"])
    if not context or any(scene.objects.get(n) is None for n in context):
        raise ValueError("Source wall context incomplete")

    with tempfile.TemporaryDirectory(dir=out) as stage:
        transfer = Path(stage) / "selected.blend"
        for ob in objects:
            world = ob.matrix_world.copy()
            ob.parent = None
            ob.matrix_world = world
        bpy.context.view_layer.update()
        bpy.data.libraries.write(str(transfer), set(objects), path_remap="ABSOLUTE", compress=True)
        prepare_review(scene, context, set(names), detail)
        camera(scene, target, close_dir, width, out / "source.png", 3)

        scene = load(base)
        before = snapshot(scene)
        base_meshes = {n for n, rec in before.items() if rec[0] == "MESH"}
        if base_meshes != {"SM_Body_Main"} or set(names).intersection(before):
            raise ValueError("Unexpected base: one accepted wall body required")
        with bpy.data.libraries.load(str(transfer), link=False) as (available, selected):
            if set(available.objects) != set(names):
                raise ValueError("Transfer library includes unexpected objects")
            selected.objects = list(names)  # Blender replaces entries with loaded objects.
        group = bpy.data.collections.new("K3 / Decorative strips")
        scene.collection.children.link(group)
        for ob in selected.objects:
            group.objects.link(ob)
            ob.hide_render = False
            ob.hide_viewport = False
        bpy.context.view_layer.update()
        output_scene = out / "floor.blend"
        bpy.ops.wm.save_as_mainfile(filepath=str(output_scene), compress=True)

    scene = load(output_scene)
    saved = snapshot(scene)
    if set(saved) != set(names) | set(before) or any(saved[n] != b for n, b in before.items()):
        raise ValueError("Saved scene changed the base or has an unexpected object set")
    errors = {}
    for n in names:
        ob = scene.objects[n]
        if mesh_digest(ob) != digests[n]:
            raise ValueError(f"Source geometry, UVs or material slots changed for {n}")
        delta = world_vertices(ob) - source_xyz[n]
        errors[n] = float(np.linalg.norm(delta, axis=1).max())
    max_error = max(errors.values())
    if max_error > 1e-5 or not np.isfinite(max_error):
        raise ValueError(f"Source world-space placement changed by {max_error} m")
    clearance = check_clearances(scene, names, req["strip_datums"])
    prepare_review(scene, base_meshes, set(names), detail)
    camera(scene, target, close_dir, width, out / "detail.png", 3)
    direction = (normal + .75 * tangent + Vector((0, 0, .76))).normalized()
    all_points = np.concatenate([world_vertices(scene.objects[n]) for n in saved if saved[n][0] == "MESH"])
    center = Vector((all_points.min(axis=0) + all_points.max(axis=0)) / 2)
    rotation = np.array((-direction).to_track_quat("-Z", "Y").to_matrix())
    projected = (all_points - np.array(center)) @ rotation
    half_width = max(abs(projected[:, 0]).max(), abs(projected[:, 1]).max() * 1200 / 664)
    camera(scene, center, direction, float(2.15 * half_width), out / "overview.png")
    deltas = [s["delta_mm"] for group in clearance.values() for s in group if "delta_mm" in s]
    statuses = [{s["status"] for s in group} for group in clearance.values()]
    summary = dict(strips=len(clearance), sections=sum(map(len, clearance.values())),
                   strips_matching=sum(k == {"match"} for k in statuses),
                   strips_with_differences=sum("different" in k for k in statuses),
                   strips_without_comparable_face=sum("no_matching_body_face" in k for k in statuses),
                   min_delta_mm=min(deltas, default=None), max_delta_mm=max(deltas, default=None),
                   tolerance_mm=.6)
    record = dict(added_names=sorted(names), detail=detail, base_unchanged=True,
                  clearance_by_strip=clearance, clearance_summary=summary,
                  max_world_error_m=max_error, per_strip_world_error_m=errors,
                  source_mesh_digests=digests, base_meshes=sorted(base_meshes),
                  blender=bpy.app.version_string, detail_target_m=list(target),
                  detail_direction=list(close_dir.normalized()), detail_view_width_m=width)
    (out / "native.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    run(*(Path(p).resolve() for p in sys.argv[sys.argv.index("--") + 1:]))
