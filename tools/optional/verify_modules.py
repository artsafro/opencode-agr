"""Run closed-loop AGR QA probes through the same STDIO entrypoint as OpenCode."""
import asyncio
import json
import os
import struct
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

import ifcopenshell
import pymeshlab
from ifctester import ids
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


async def verify():
    env = {key: os.environ[key] for key in ("APPDATA", "LOCALAPPDATA", "WINDIR", "PROGRAMDATA", "TMP")
           if key in os.environ}
    server = StdioServerParameters(command=sys.executable, args=["-B", "-I", str(HERE / "agr_qa.py")], env=env)
    with tempfile.TemporaryDirectory(prefix="module-probe-", dir=ROOT / "jobs") as directory:
        folder = Path(directory)
        mesh = pymeshlab.MeshSet()
        mesh.create_cube()
        mesh.save_current_mesh(str(folder / "cube.ply"))
        subprocess.run(["C:/Program Files/Blender Foundation/Blender 5.1/blender.exe", "-b",
                        "--factory-startup", "--disable-autoexec", "--offline-mode", "--python-exit-code", "1",
                        "--python-expr", "import bpy,sys;bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])",
                        "--", str(folder / "cube.blend")], check=True, timeout=90, stdout=subprocess.DEVNULL)
        model = ifcopenshell.file(schema="IFC4")
        model.create_entity("IfcBuildingStorey", GlobalId=ifcopenshell.guid.new(), Name="L1", Elevation=3.15)
        model.write(str(folder / "test.ifc"))
        rules = ids.Ids(title="AGR probe")
        spec = ids.Specification(name="Storey name")
        spec.applicability.append(ids.Entity(name="IFCBUILDINGSTOREY"))
        spec.requirements.append(ids.Attribute(name="Name", value="L1"))
        rules.specifications.append(spec)
        rules.to_xml(str(folder / "test.ids"))
        chunk = json.dumps({"asset": {"version": "2.0"}, "scene": 0, "scenes": [{}]}).encode()
        chunk += b" " * (-len(chunk) % 4)
        (folder / "test.glb").write_bytes(struct.pack("<4sIII4s", b"glTF", 2, 20 + len(chunk), len(chunk), b"JSON") + chunk)
        async with stdio_client(server) as pipes, ClientSession(*pipes) as client:
            await client.initialize()
            async def call(name, **kwargs):
                print("Checking", name, flush=True)
                result = await asyncio.wait_for(client.call_tool(name, kwargs), 90)
                assert not result.isError, result.content
                return json.loads(result.content[0].text)

            for filename, name in [("cube.ply", ""), ("cube.blend", "Cube")]:
                topology = await call("mesh_topology", path=str(folder / filename), object_name=name)
                assert topology["triangles"] == 12 and topology["nonmanifold_edges"] == 0
            levels = await call("ifc_storeys", path=str(folder / "test.ifc"))
            assert levels["storeys"][0]["name"] == "L1" and levels["count"] == 1
            checks = await call("validate_ids", ifc_path=str(folder / "test.ifc"), ids_path=str(folder / "test.ids"))
            assert checks["specifications"][0]["passed"] and checks["specifications"][0]["applicable_entities"] == 1
            outcome = await call("validate_glb", path=str(folder / "test.glb"))
            assert outcome["numErrors"] == 0, outcome
            refusal = await client.call_tool("mesh_topology", {"path": str(HERE / "agr_qa.py")})
            assert refusal.isError
            print(json.dumps({"status": "ok", "test_scope": ["mesh_ply", "mesh_blend", "ifc", "ids", "glb"],
                              "mesh": topology, "levels": levels, "ids": checks, "glb_errors": outcome["numErrors"],
                              "versions": {package: version(package) for package in
                                           ("pymeshlab", "ifcopenshell-mcp", "ifctester", "mcp-for-blender")}}))

asyncio.run(verify())
