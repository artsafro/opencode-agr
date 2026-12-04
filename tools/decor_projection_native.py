"""Read the selected strip meshes in the source copy. No Blender writes."""
import json
import sys
from pathlib import Path

import bpy
import numpy as np


def extract(selection, destination):
    groups = json.loads(selection.read_text(encoding="utf-8"))["groups"]
    names = next(row["names"] for row in groups if row["part"] == "Mullions")
    triangles, owners = [], []
    for i, name in enumerate(names):
        obj = bpy.context.scene.objects[name]
        mesh = obj.data
        mesh.calc_loop_triangles()
        indices = np.array([tuple(tri.vertices) for tri in mesh.loop_triangles])
        coords = np.array([tuple(vertex.co) for vertex in mesh.vertices])
        matrix = np.array(obj.matrix_world)
        world = coords @ matrix[:3, :3].T + matrix[:3, 3]
        triangles.extend(world[indices])
        owners.extend([i] * len(indices))
    np.savez_compressed(destination, triangles=triangles, owners=owners, names=names)


if __name__ == "__main__":
    extract(*(Path(s) for s in sys.argv[sys.argv.index("--")+1:]))
