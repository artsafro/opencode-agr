import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BLENDER = Path("C:/Program Files/Blender Foundation/Blender 5.1/blender.exe")


def check(path, object_name):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import numpy as np
    import pymeshlab

    source = Path(path)
    meshes = pymeshlab.MeshSet()
    polygon_ids = None
    if source.suffix.lower() == ".blend":
        if not object_name:
            raise ValueError("Provide the exact mesh object name")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "mesh.npz"
            subprocess.run([str(BLENDER), "-b", "--factory-startup", "--disable-autoexec",
                            "--offline-mode", str(source), "--python-exit-code", "1",
                            "--python", str(HERE / "extract_mesh.py"), "--", object_name, str(output)],
                           check=True, timeout=240, stdout=subprocess.DEVNULL)
            with np.load(output, allow_pickle=False) as arrays:
                meshes.add_mesh(pymeshlab.Mesh(arrays["vertices"], arrays["triangles"]))
                polygon_ids = arrays["polygons"]
    else:
        meshes.load_new_mesh(str(source))
    measures = meshes.get_topological_measures()
    meshes.compute_selection_by_self_intersections_per_face()
    selected = np.flatnonzero(meshes.current_mesh().face_selection_array())
    sample = selected if polygon_ids is None else np.unique(polygon_ids[selected])
    return {"object": object_name or source.name, "triangles": meshes.current_mesh().face_number(),
            "border_edges": int(measures["boundary_edges"]),
            "nonmanifold_edges": int(measures["non_two_manifold_edges"]),
            "nonmanifold_vertices": int(measures["non_two_manifold_vertices"]),
            "self_intersecting_triangles": len(selected), "sample_face_indices": sample[:128].tolist()}


if __name__ == "__main__":
    source, name, output = sys.argv[1:]
    Path(output).write_text(json.dumps(check(source, name)), encoding="utf-8")

