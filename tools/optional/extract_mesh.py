"""Blender worker for extracting a named mesh for read-only topology inspection."""
import sys
import bpy
import numpy as np

name, output = sys.argv[sys.argv.index("--") + 1:]
obj = bpy.data.objects[name].evaluated_get(bpy.context.evaluated_depsgraph_get())
if obj.type != "MESH":
    raise ValueError("Expected a mesh object")
mesh = obj.to_mesh()
try:
    mesh.calc_loop_triangles()
    vertices = np.array([tuple(obj.matrix_world @ v.co) for v in mesh.vertices], dtype=float)
    triangles = np.array([tuple(t.vertices) for t in mesh.loop_triangles], dtype=np.int32)
    polygons = np.array([t.polygon_index for t in mesh.loop_triangles], dtype=np.int32)
    np.savez(output, vertices=vertices, triangles=triangles, polygons=polygons)
finally:
    obj.to_mesh_clear()
