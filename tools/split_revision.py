"""Apply reviewed window/decor/deferred assignments to a new AGR Step 0 Blender scene."""
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

import bpy
import numpy as np


TARGETS = {"windows": "WINDOWS", "decor": "DECOR", "deferred": "UNCLASSIFIED"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def mesh_digest(mesh):
    """Cover geometry, topology, surface assignments and UVs across native save/readback."""
    digest = hashlib.sha256()
    for elements, key, components, dtype in (
        (mesh.vertices, "co", 3, np.float32),
        (mesh.edges, "vertices", 2, np.int32),
        (mesh.loops, "vertex_index", 1, np.int32),
        (mesh.polygons, "loop_total", 1, np.int32),
        (mesh.polygons, "material_index", 1, np.int32),
    ):
        buffer = np.empty(len(elements) * components, dtype=dtype)
        elements.foreach_get(key, buffer)
        digest.update(buffer)
    for layer in mesh.uv_layers:
        uv = np.empty(len(layer.uv) * 2, dtype=np.float32)
        layer.uv.foreach_get("vector", uv)
        digest.update(layer.name.encode("utf-8"))
        digest.update(uv)
    return digest.hexdigest()


def scene_snapshot():
    bpy.context.view_layer.update()
    state = {}
    geometry = {}
    for obj in bpy.context.scene.objects:
        mesh = obj.data if obj.type == "MESH" else None
        if mesh is not None and mesh.name not in geometry:
            geometry[mesh.name] = mesh_digest(mesh)
        state[obj.name] = {
            "type": obj.type,
            "mesh": mesh.name if mesh is not None else None,
            "materials": [s.material.name if s.material else None for s in obj.material_slots],
            "parent": obj.parent.name if obj.parent else None,
            "collections": sorted(c.name for c in obj.users_collection),
            "color": tuple(obj.color),
            "world": np.array(obj.matrix_world),
        }
    return state, geometry


def apply_revision(source, packet_path, out):
    assignments = read_json(source.with_name("assign.json"))
    layers = {layer["id"]: layer for layer in assignments["layers"]}
    packet = read_json(packet_path)
    if not set(TARGETS).issubset(packet):
        raise ValueError("The selection must include windows, decor and deferred groups")
    dest = out / "scene_layers_revised.blend"
    manifest = out / "revision.json"
    temp = out / "scene_layers_revised.pending.blend"
    if not out.is_dir() or any(p.exists() for p in (dest, manifest, temp)):
        raise ValueError("Choose a new revision output in a versioned directory")

    before, geometry = scene_snapshot()
    actual_meshes = {name for name, row in before.items() if row["type"] == "MESH"}
    if actual_meshes != set(assignments["objects"]):
        raise ValueError("Opened scene differs from the Step 0 assignment inventory")
    for name, layer_id in assignments["objects"].items():
        owner = layers[layer_id]["max_layer"]
        if before[name]["parent"] != owner or before[name]["collections"] != [owner]:
            raise ValueError(f"Current scene ownership differs from Step 0 for {name}")
    edits = {}
    for group, layer_id in TARGETS.items():
        names = packet[group]
        if not isinstance(names, list):
            raise ValueError(f"{group}: expected an array of exact scene object names")
        target = layers[layer_id]["max_layer"]
        root = bpy.data.objects.get(target)
        collection = bpy.data.collections.get(target)
        if not root or root.type != "EMPTY" or not collection or root.name not in collection.objects:
            raise ValueError(f"Missing proposed layer or root: {target}")
        for name in names:
            if name in edits or name not in actual_meshes:
                raise ValueError(f"Missing or duplicate mesh in {group}: {name}")
            edits[name] = {"group": group, "previous": before[name]["parent"], "target": target}

    for name, edit in edits.items():
        target = edit["target"]
        if edit["previous"] == target:
            continue
        obj = bpy.data.objects[name]
        world = obj.matrix_world.copy()
        bpy.data.collections[target].objects.link(obj)
        bpy.data.collections[edit["previous"]].objects.unlink(obj)
        obj.parent = bpy.data.objects[target]
        obj.matrix_world = world
        rgb = layers[TARGETS[edit["group"]]]["color"]
        obj.color = tuple(v / 255 for v in rgb) + (1.0,)

    source_hash = file_hash(source)
    bpy.ops.wm.save_as_mainfile(filepath=str(temp), copy=True)
    bpy.ops.wm.open_mainfile(filepath=str(temp), load_ui=False)
    after, saved_geometry = scene_snapshot()
    if set(after) != set(before) or saved_geometry != geometry:
        raise ValueError("Scene object inventory or mesh data changed in the saved revision")
    for name, old in before.items():
        new = after[name]
        if not np.allclose(old["world"], new["world"], rtol=0, atol=0.00001):
            raise ValueError(f"World transform changed in the saved revision: {name}")
        expected = {k: v for k, v in old.items() if k != "world"}
        if name in edits and edits[name]["previous"] != edits[name]["target"]:
            edit = edits[name]
            expected.update(parent=edit["target"], collections=[edit["target"]])
            rgb = layers[TARGETS[edit["group"]]]["color"]
            expected["color"] = tuple(float(np.float32(c / 255)) for c in rgb) + (1.0,)
        if expected != {k: v for k, v in new.items() if k != "world"}:
            raise ValueError(f"Saved scene differs from expected assignment: {name}")
    if file_hash(source) != source_hash:
        raise ValueError("Source scene changed during the correction")
    os.rename(temp, dest)
    report = {
        "schema": "agr-split-revision/1", "source_blend": str(source),
        "source_sha256": source_hash, "selection_sha256": file_hash(packet_path),
        "scene": dest.name, "scene_sha256": file_hash(dest), "mesh_count": len(actual_meshes),
        "layer_counts": dict(Counter(after[name]["parent"] for name in actual_meshes)),
        "groups": {group: len(packet[group]) for group in TARGETS}, "assignments": edits,
        "verification": "Saved scene reopened. Checked object names, transforms, mesh buffers, UVs, materials, colors, parents and collections.",
    }
    with manifest.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print("SPLIT_REVISION_OK", len(actual_meshes), report["groups"])


if __name__ == "__main__":
    packet, folder = sys.argv[sys.argv.index("--") + 1:]
    apply_revision(Path(bpy.data.filepath).resolve(strict=True), Path(packet), Path(folder))
