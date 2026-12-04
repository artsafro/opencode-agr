"""Read two native scenes at one facade station without saving either scene."""
import json
from pathlib import Path
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from body_readback import camera, setup, station


def section(objects, center, inward, along):
    segments = []
    for obj in objects:
        mesh = obj.data
        mesh.calc_loop_triangles()
        vertices = []
        for vertex in mesh.vertices:
            point = obj.matrix_world @ vertex.co
            delta = point - center
            vertices.append((delta.dot(along), delta.dot(inward), point.z))
        for tri in mesh.loop_triangles:
            corners = [vertices[i] for i in tri.vertices]
            hits = []
            for a, b in zip(corners, corners[1:] + corners[:1]):
                if (a[0] <= 0 < b[0]) or (b[0] <= 0 < a[0]):
                    t = -a[0] / (b[0] - a[0])
                    hits.append([a[k] + t * (b[k] - a[k]) for k in (1, 2)])
            if len(hits) == 2 and min(p[0] for p in hits) < 1 and max(p[0] for p in hits) > -.2:
                segments.append(hits)
    return segments


def depth(segments, level):
    intervals = sorted(sorted([a[0], b[0]]) for a, b in segments
                       if max(abs(a[1]-level), abs(b[1]-level)) < .0006)
    extent = 0.
    for start, stop in intervals:
        if start > extent + .0006:
            break
        if stop > extent:
            extent = stop
    if extent < .001:
        raise ValueError("No connected opening face at the specified level")
    return extent


def main(packet, out):
    row = packet["row"]
    width = row["s1"] - row["s0"]
    height = row["top_m"] - row["bottom_m"]
    center, outward = station(packet["ring"], (row["s0"] + row["s1"]) / 2)
    center.z = (row["top_m"] + row["bottom_m"]) / 2
    along = Vector((-outward.y, outward.x, 0))
    direction = outward + along * .25 + Vector((0, 0, .22))
    evidence = {}
    for kind in ("source", "model"):
        bpy.ops.wm.open_mainfile(filepath=packet[kind], load_ui=False)
        scene = bpy.context.scene
        names = packet["walls"] if kind == "source" else ["SM_Body_Main"]
        objects = [scene.objects[name] for name in names]
        if any(obj.type != "MESH" for obj in objects):
            raise ValueError("Expected native wall meshes")
        for obj in scene.objects:
            if obj.type == "MESH":
                obj.hide_render = obj.name not in names
        for obj in objects:
            for collection in obj.users_collection:
                collection.hide_render = False
            obj.color = (.66, .68, .69, 1) if kind == "source" else (.47, .73, .76, 1)
        segments = section(objects, center, -outward, along)
        values = {key: depth(segments, row[level]) for key, level in
                  (("head","top_m"), ("sill","bottom_m"))}
        for key, actual in values.items():
            expected = row["source_face_depths_m"][key] if kind == "source" else row["reveal_m"]
            if abs(actual-expected) > .001:
                raise ValueError(f"{kind} {key}: native section {actual} disagrees with {expected}")
        evidence[kind] = {"segments": segments, "depths": values}
        setup(scene)
        camera(scene, center, direction, max(width*1.4, height*2.1), out / (kind+".png"), 2)
    (out / "section.json").write_text(json.dumps(evidence),encoding="utf-8")


if __name__ == "__main__":
    packet, out = map(Path, sys.argv[sys.argv.index("--")+1:])
    main(json.loads(packet.read_bytes()), out)
