"""Independent readback of a saved body and its source walls in isolated Blender."""
import json
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree


def read_geometry(objects):
    vertices, faces = [], []
    for obj in objects:
        base = len(vertices)
        vertices.extend(obj.matrix_world @ v.co for v in obj.data.vertices)
        faces.extend(tuple(base + i for i in face.vertices) for face in obj.data.polygons)
    return vertices, faces


def section(vertices, faces, elevation):
    lines = []
    for face in faces:
        hits = []
        for i, j in zip(face, (*face[1:], face[0])):
            a, b = vertices[i], vertices[j]
            if (a.z <= elevation < b.z) or (b.z <= elevation < a.z):
                v = a.lerp(b, (elevation - a.z) / (b.z - a.z))
                hits.append([round(v.x, 5), round(v.y, 5)])
        for a, b in zip(hits[::2], hits[1::2]):
            if a != b:
                lines.append([a, b])
    return lines


def station(xy, s):
    for start, end in zip(xy, xy[1:] + xy[:1]):
        a, b = Vector((*start, 0)), Vector((*end, 0))
        side = b - a
        if s <= side.length + 1e-6:
            direction = side.normalized()
            return a + s * direction, Vector((direction.y, -direction.x, 0))
        s -= side.length
    raise ValueError("Station outside ring")


def probes(data, bvh):
    results = []
    levels = data["loops"] + [data["step"]]
    for ring, left, right, sill, head, depth in data["windows"]:
        blocked = []
        for lateral in (0.15, 0.5, 0.85):
            at = left + (right - left) * lateral
            pt, outward = station(data["rings"][ring]["xy"], at)
            for height in (0.15, 0.5, 0.85):
                pt.z = data["z0"] + levels[sill] + (levels[head] - levels[sill]) * height
                # Start 2 mm in front of the facade and stop 1 mm before the reveal back.
                # Geometry elsewhere in the building must not occlude this local test.
                where, _, _, _ = bvh.ray_cast(pt + outward * 0.002, -outward, depth + 0.001)
                if where is not None:
                    blocked.append({"position_m": list(pt), "hit_m": list(where)})
        results.append({"ring": ring, "left_m": left, "right_m": right, "rays": 9, "blocked": blocked})
    return results


def setup(scene):
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x, scene.render.resolution_y = 1200, 664
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.film_transparent = False
    sh = scene.display.shading
    sh.light = "STUDIO"
    sh.color_type = "OBJECT"
    sh.show_cavity = True
    sh.background_type = "WORLD"
    if scene.world is None:
        scene.world = bpy.data.worlds.new("Review background")
    scene.world.color = (0.9, 0.93, 0.95)
    sh.show_shadows = False
    scene.view_settings.view_transform = "Standard"


def camera(scene, target, direction, width, out, depth=None):
    cam = bpy.data.cameras.new("QA")
    ob = bpy.data.objects.new("QA", cam)
    scene.collection.objects.link(ob)
    direction = direction.normalized()
    distance = 100 + width
    ob.location = target + distance * direction
    ob.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    cam.type, cam.ortho_scale = "ORTHO", width
    cam.clip_start = 0.05 if depth is None else distance - depth
    cam.clip_end = distance + (1000 if depth is None else depth)
    scene.camera = ob
    scene.render.filepath = str(out)
    bpy.ops.render.render(write_still=True)
    bpy.data.objects.remove(ob, do_unlink=True)


def add_edge_lines(obj, radius):
    curve = bpy.data.curves.new("Readable lattice", "CURVE")
    curve.dimensions, curve.bevel_depth, curve.bevel_resolution = "3D", radius, 0
    for edge in obj.data.edges:
        spline = curve.splines.new("POLY")
        spline.points.add(1)
        for point, index in zip(spline.points, edge.vertices):
            point.co = (*obj.data.vertices[index].co, 1.0)
    lines = bpy.data.objects.new(curve.name, curve)
    bpy.context.scene.collection.objects.link(lines)
    lines.matrix_world = obj.matrix_world.copy()
    lines.color = (0.035, 0.13, 0.16, 1)
    return curve


def run(request, out):
    plan = request["plan"]
    scene = bpy.context.scene
    meshes = [ob for ob in scene.objects if ob.type == "MESH"]
    if len(meshes) != 1 or meshes[0].name != "SM_Body_Main":
        raise ValueError("Saved wall scene must contain exactly SM_Body_Main")
    body = meshes[0]
    bm = bmesh.new()
    try:
        bm.from_mesh(body.data)
        if any(len(f.verts) != 4 or f.calc_area() <= 1e-10 for f in bm.faces):
            raise ValueError("Degenerate or non-quad face in saved wall mesh")
        if any(len(e.link_faces) not in (1, 2) for e in bm.edges):
            raise ValueError("Isolated or overconnected edge in the wall mesh")
        boundary = sum(e.is_boundary for e in bm.edges)
    finally:
        bm.free()
    vertices, faces = read_geometry(meshes)
    z0, z1 = min(v.z for v in vertices), max(v.z for v in vertices)
    if abs(z0 - plan["z0"]) > 0.0001 or abs(z1 - plan["z0"] - plan["step"]) > 0.0001:
        raise ValueError("Saved wall geometry has unexpected vertical placement")
    floor_z = z0 + (z1 - z0) * 0.075
    body_lines = section(vertices, faces, floor_z)
    bvh = BVHTree.FromPolygons(vertices, faces)
    body_probes = probes(plan, bvh)
    levels = plan["loops"] + [plan["step"]]
    hints = request.get("detail_xy")
    candidates = []
    for ring, a, b, low, high, _ in plan["windows"]:
        pt, normal = station(plan["rings"][ring]["xy"], (a + b) / 2)
        if hints:
            distance = (pt - Vector((*hints, 0))).length
        else:
            distance = -(b - a)
        pt.z = z0 + (levels[low] + levels[high]) / 2
        candidates.append((distance, pt, normal, b - a, levels[high] - levels[low]))
    _, detail, normal, opening_width, opening_height = min(candidates, key=lambda x: x[0])
    tangent = Vector((-normal.y, normal.x, 0))
    detail_direction = normal + tangent * 0.22 + Vector((0, 0, 0.17))
    detail_width = max(opening_width * 1.5, opening_height * (1200 / 664) * 1.4)
    near_depth = max(2.5, detail_width * 0.32)
    cam_dir = Vector((1.0, -1.45, 0.85)).normalized()
    center = Vector([(min(v[k] for v in vertices) + max(v[k] for v in vertices)) / 2 for k in range(3)])
    rot = (-cam_dir).to_track_quat("-Z", "Y")
    projected = [rot.inverted() @ (v - center) for v in vertices]
    width = 2.14 * max(max(abs(v.x), 1200 / 664 * abs(v.y)) for v in projected)
    body.color = (0.47, 0.73, 0.76, 1)
    setup(scene)
    line = add_edge_lines(body, width / 2400)
    camera(scene, center, cam_dir, width, out / "overview.png")
    line.bevel_depth = detail_width / 2000
    camera(scene, detail, detail_direction, detail_width, out / "detail.png", near_depth)

    bpy.ops.wm.open_mainfile(filepath=request["source_scene"], load_ui=False)
    scene = bpy.context.scene
    lookup = {ob.name: ob for ob in scene.objects if ob.type == "MESH"}
    src = [lookup[n] for n in request["wall_names"]]
    visible = set(src)
    for obj in scene.objects:
        if obj.type == "MESH":
            obj.hide_render = obj not in visible
    for obj in src:
        for col in obj.users_collection:
            col.hide_render = False
        obj.color = (0.63, 0.65, 0.68, 1)
    sverts, sfaces = read_geometry(src)
    source_probes = probes(plan, BVHTree.FromPolygons(sverts, sfaces))
    source_lines = section(sverts, sfaces, floor_z)
    if not source_lines or not body_lines:
        raise ValueError("No geometry at the comparison section in one of the saved scenes")
    setup(scene)
    camera(scene, detail, detail_direction, detail_width, out / "source_detail.png", near_depth)
    report = {"blender": bpy.app.version_string, "vertices": len(vertices), "quads": len(faces),
              "z_min_m": z0, "z_max_m": z1, "openings": len(body_probes), "boundary_edges": boundary,
              "source_wall_count": len(src), "detail_xy_m": list(detail)[:2], "section_z_m": floor_z,
              "sections_xy_m": {"body": body_lines, "source": source_lines},
              "body_probes": body_probes, "source_probes": source_probes,
              "body_failed_probes": sum(len(p["blocked"]) for p in body_probes),
              "source_failed_probes": sum(len(p["blocked"]) for p in source_probes)}
    (out / "native_readback.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    request_file, directory = map(Path, sys.argv[sys.argv.index("--") + 1:])
    run(json.loads(request_file.read_text(encoding="utf-8")), directory)
