"""Background-only recipe executor and independent saved-scene readback."""
import json
import math
import re
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector


def vector(value, length=3):
    if not isinstance(value, (list, tuple)) or len(value) != length or not all(math.isfinite(x) for x in value):
        raise ValueError(f"Expected {length} finite coordinates")
    return Vector(value)


def mesh_object(name, vertices, faces, collection):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    if mesh.validate():
        raise ValueError(f"Invalid mesh topology in {name}")
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    return obj


def build_part(row, collection, sources):
    name = row["part"]
    op = row["op"]
    if op == "copy":
        names = row.get("names")
        if not isinstance(names, list) or not names or len(names) != len(set(names)):
            raise ValueError(f"{name}: provide unique exact source object names")
        results = []
        for key in names:
            source = sources.get(key)
            if not source or source.type != "MESH":
                raise ValueError(f"Missing source mesh: {key}")
            obj = bpy.data.objects.new(name + "_" + key, source.data.copy())
            collection.objects.link(obj)
            obj.matrix_world = source.matrix_world.copy()
            results.append(obj)
        return results
    if op == "box":
        size = vector(row["size"])
        if min(size) <= 0:
            raise ValueError("Box dimensions must be positive")
        center = vector(row["center"])
        angle = float(row.get("yaw_deg", 0))
        if not math.isfinite(angle):
            raise ValueError("Invalid yaw_deg")
        rotation = Matrix.Rotation(math.radians(angle), 3, "Z")
        vertices = [center + rotation @ Vector((x * size.x/2, y * size.y/2, z * size.z/2))
                    for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)]
        faces = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    elif op == "mesh":
        vertices = [vector(v) for v in row["vertices"]]
        faces = row["faces"]
        if not faces or any(len(face) < 3 or any(not isinstance(i, int) or i < 0 or i >= len(vertices)
                                                 for i in face) for face in faces):
            raise ValueError(f"Invalid face indices in {name}")
    else:
        raise ValueError(f"Unsupported recipe operation {op}")
    return [mesh_object(name, vertices, faces, collection)]


def metrics(scene):
    rows = {}
    for obj in scene.objects:
        if obj.type != "MESH":
            continue
        identifier = obj["agr_part"]
        row = rows.setdefault(identifier, {"objects": 0, "triangles": 0, "boundary_edges": 0,
                                          "overconnected_edges": 0, "zero_area_faces": 0,
                                          "min_m": [math.inf] * 3, "max_m": [-math.inf] * 3})
        mesh = obj.data
        if not mesh.vertices or not mesh.polygons:
            raise ValueError(f"Empty geometry: {obj.name}")
        mesh.calc_loop_triangles()
        row["objects"] += 1
        row["triangles"] += len(mesh.loop_triangles)
        bm = bmesh.new()
        try:
            bm.from_mesh(mesh)
            row["boundary_edges"] += sum(len(e.link_faces) == 1 for e in bm.edges)
            row["overconnected_edges"] += sum(len(e.link_faces) > 2 for e in bm.edges)
            row["zero_area_faces"] += sum(f.calc_area() <= 1e-10 for f in bm.faces)
        finally:
            bm.free()
        for vertex in mesh.vertices:
            point = obj.matrix_world @ vertex.co
            for i in range(3):
                if not math.isfinite(point[i]):
                    raise ValueError(f"Nonfinite coordinates in {obj.name}")
                row["min_m"][i] = min(row["min_m"][i], point[i])
                row["max_m"][i] = max(row["max_m"][i], point[i])
    if not rows:
        raise ValueError("Pilot contains no meshes")
    return {"blender": bpy.app.version_string, "scene": scene.name, "parts": rows}


def render(scene, out, view, default_target, default_width):
    name = view["name"]
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,50}", name):
        raise ValueError("Invalid review view name")
    target = vector(view.get("target", list(default_target)))
    direction = vector(view.get("direction", [1.0, -1.4, 0.85]))
    width = float(view.get("width_m", default_width))
    if not math.isfinite(width) or width <= 0 or direction.length <= 1e-8:
        raise ValueError("Invalid camera width or direction")
    camera = bpy.data.cameras.new("Review_" + name)
    obj = bpy.data.objects.new(camera.name, camera)
    scene.collection.objects.link(obj)
    obj.location = target + direction.normalized() * (default_width + width) * 2
    obj.rotation_euler = (target - obj.location).to_track_quat("-Z", "Y").to_euler()
    camera.type = "ORTHO"
    camera.ortho_scale = width
    camera.clip_start = 0.001
    camera.clip_end = (default_width + width) * 8
    scene.camera = obj
    scene.render.filepath = str(out / (name + ".png"))
    bpy.ops.render.render(write_still=True, scene=scene.name)
    return obj


def build(source, out, recipe):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(source), use_image_search=False)
    bpy.context.view_layer.update()
    src = bpy.context.scene
    sources = {obj.name: obj for obj in src.objects}
    scene = bpy.data.scenes.new("AGR_Pilot")
    scene.unit_settings.system = "METRIC"
    collections = {}
    for row in recipe["parts"]:
        part = row["part"]
        if part not in collections:
            group = bpy.data.collections.new("Part_" + part)
            scene.collection.children.link(group)
            collections[part] = group
        objects = build_part(row, collections[part], sources)
        color = row.get("color")
        if color is not None:
            rgba = vector(color, 4)
            if min(rgba) < 0 or max(rgba) > 1:
                raise ValueError("Material color components must be in [0,1]")
            mat = bpy.data.materials.new("Preview_" + part)
            mat.diffuse_color = rgba
        for obj in objects:
            obj["agr_part"] = part
            if color is not None:
                obj.data.materials.clear()
                obj.data.materials.append(mat)
    bpy.context.window.scene = scene
    bpy.data.scenes.remove(src)
    bpy.data.orphans_purge(do_recursive=True)
    bpy.context.view_layer.update()
    stats = metrics(scene)
    rows = tuple(stats["parts"].values())
    lo = Vector(min(r["min_m"][i] for r in rows) for i in range(3))
    hi = Vector(max(r["max_m"][i] for r in rows) for i in range(3))
    center = (lo + hi) * 0.5
    width = max(0.1, (hi - lo).length * 1.8)
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.color_type = "MATERIAL"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.show_shadows = True
    scene.display.shading.show_cavity = True
    scene.render.resolution_x, scene.render.resolution_y = 1024, 768
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    views = [{"name": "overview"}, *recipe["views"]]
    if len(views) > 8 or len({v["name"].lower() for v in views}) != len(views):
        raise ValueError("Provide up to seven uniquely named additional views")
    cameras = [render(scene, out, view, center, width) for view in views]
    scene.camera = cameras[0]
    scene.render.filepath = "//"
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.region_3d.view_location = center
                space.region_3d.view_distance = width
    bpy.context.preferences.filepaths.file_preview_type = "NONE"
    bpy.ops.wm.save_as_mainfile(filepath=str(out / "pilot.blend"), compress=True)


if __name__ == "__main__":
    action, source_path, out_path = sys.argv[sys.argv.index("--") + 1:]
    output = Path(out_path)
    if action == "build":
        request = json.loads((output / "recipe.json").read_text(encoding="utf-8"))
        build(Path(source_path), output, request)
    elif action == "verify":
        request = json.loads((output / "recipe.json").read_text(encoding="utf-8"))
        bpy.ops.wm.open_mainfile(filepath=str(output / "pilot.blend"), load_ui=False)
        report = metrics(bpy.context.scene)
        if set(report["parts"]) != {part["part"] for part in request["parts"]}:
            raise ValueError("Saved scene does not contain the requested parts")
        (output / "readback.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    elif action == "export":
        bpy.ops.wm.open_mainfile(filepath=str(source_path), load_ui=False)
        result = bpy.ops.export_scene.fbx(filepath=str(output / "pilot.fbx"), object_types={"MESH"},
                                          use_custom_props=True, bake_anim=False, path_mode="STRIP")
        if "FINISHED" not in result:
            raise ValueError(f"Blender FBX export returned {result}")
    elif action == "verify_fbx":
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.fbx(filepath=str(source_path), use_custom_props=True, use_image_search=False)
        bpy.context.view_layer.update()
        report = metrics(bpy.context.scene)
        (output / "fbx_readback.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        raise ValueError("Invalid worker action")
