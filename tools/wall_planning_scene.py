"""Blender worker: isolate signed-off source meshes and verify a saved native floor."""
import json
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from split_revision import file_hash, mesh_digest


def prepare(task_path, output):
    task = json.loads(task_path.read_bytes())
    selection = json.loads(Path(task["selection"]).read_bytes())
    source = Path(task["source"])
    if file_hash(source) != task["source_sha256"]:
        raise ValueError("Planning scene source changed")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if "FINISHED" not in bpy.ops.import_scene.fbx(filepath=str(source), use_image_search=False):
        raise ValueError("Failed to read accepted FBX")
    bpy.context.view_layer.update()
    classes = {group["part"]: group["class"] for group in task["groups"]}
    membership = {name: group["part"] for group in selection["groups"] for name in group["names"]}
    before = {}
    for name in membership:
        obj = bpy.data.objects[name]
        if obj.type != "MESH":
            raise ValueError(f"Not a mesh: {name}")
        before[name] = (mesh_digest(obj.data), obj.matrix_world.copy(), tuple(obj.color),
                        [slot.material.name if slot.material else None for slot in obj.material_slots])
    layers = {}
    for part in classes:
        layer = bpy.data.collections.new(part)
        bpy.context.scene.collection.children.link(layer)
        layers[part] = layer
    for name, part in membership.items():
        obj = bpy.data.objects[name]
        obj.parent = None
        obj.matrix_world = before[name][1]
        for collection in list(obj.users_collection):
            collection.objects.unlink(obj)
        layers[part].objects.link(obj)
    bpy.data.batch_remove([obj for obj in bpy.data.objects if obj.name not in membership])
    bpy.data.batch_remove([col for col in bpy.data.collections if col not in layers.values()])
    for part, layer in layers.items():
        layer.name = part
        if layer.name != part:
            raise ValueError(f"Planning layer name changed: {part}")
    dest = output / "floor.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(dest))
    bpy.ops.wm.open_mainfile(filepath=str(dest), load_ui=False)
    bpy.context.view_layer.update()
    if {obj.name for obj in bpy.context.scene.objects} != set(membership):
        raise ValueError("Unexpected floor objects after native readback")
    rows, triangle_groups, labels = [], [], []
    part_order = list(classes)
    for name, expected in membership.items():
        obj = bpy.data.objects[name]
        geo, world, color, materials = before[name]
        owners = [layer.name for layer in obj.users_collection]
        if (owners != [expected] or mesh_digest(obj.data) != geo
                or not np.allclose(np.array(world), np.array(obj.matrix_world), rtol=0, atol=1e-5)
                or tuple(obj.color) != color or materials !=
                [slot.material.name if slot.material else None for slot in obj.material_slots]):
            raise ValueError(f"Native floor readback failed for {name}")
        rows.append({"name": name, "layer": owners[0], "family": classes[expected]})
        mesh = obj.data
        mesh.calc_loop_triangles()
        indices = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
        mesh.loop_triangles.foreach_get("vertices", indices)
        vertices = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", vertices)
        transform = np.array(obj.matrix_world)
        points = vertices.reshape(-1, 3) @ transform[:3, :3].T + transform[:3, 3]
        triangle_groups.append(points[indices].reshape(-1, 3, 3))
        labels.append(np.full(len(mesh.loop_triangles), part_order.index(expected)))
    if file_hash(source) != task["source_sha256"]:
        raise ValueError("FBX changed during native readback")
    np.savez(output / "geometry.npz", triangles=np.concatenate(triangle_groups), labels=np.concatenate(labels))
    readback = {"scene_sha256": file_hash(dest), "source_sha256": task["source_sha256"],
                "selection_digest": task["selection_digest"], "layers": part_order, "objects": rows}
    (output / "readback.json").write_text(json.dumps(readback, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    task, directory = sys.argv[sys.argv.index("--") + 1:]
    prepare(Path(task), Path(directory))
