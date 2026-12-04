"""Read-only project checks for part geometry, IFC requirements and self-contained GLB."""
import json
import sys
import subprocess
import tempfile
from pathlib import Path

from mcp.server.fastmcp import FastMCP

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

NODE = Path("C:/Program Files/nodejs/node.exe")
mcp = FastMCP("AGR QA")


def project_file(value, extensions, folders):
    path = (ROOT / value).resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in extensions:
        raise ValueError("Unexpected file type")
    if not any(path.is_relative_to((ROOT / folder).resolve()) for folder in folders):
        raise ValueError("Provide a file inside the project's " + " or ".join(folders))
    return path


def run_worker(script, *args):
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "report.json"
        result = subprocess.run([sys.executable, "-B", "-I", str(HERE / script),
                                 *map(str, args), str(report)], capture_output=True, timeout=300,
                                stdin=subprocess.DEVNULL)
        if result.returncode:
            raise ValueError(result.stderr.decode("utf-8", "replace")[-1600:])
        return json.loads(report.read_text(encoding="utf-8"))


@mcp.tool()
def mesh_topology(path: str, object_name: str = "") -> dict:
    """Check one saved .blend mesh by exact object name, or a standalone .stl/.ply in jobs/. Face samples refer to evaluated polygons for .blend. Read-only."""
    source = project_file(path, {".blend", ".ply", ".stl"}, ["jobs"])
    return run_worker("mesh_worker.py", source, object_name)


@mcp.tool()
def ifc_storeys(path: str) -> dict:
    """Read IFC storey names, IDs and elevations in source project units."""
    source = project_file(path, {".ifc"}, ["inputs", "jobs"])
    return run_worker("ifc_worker.py", source)


@mcp.tool()
def validate_ids(ifc_path: str, ids_path: str) -> dict:
    """Validate the supplied IFC file against the supplied IDS specification."""
    source = project_file(ifc_path, {".ifc"}, ["inputs", "jobs"])
    rules = project_file(ids_path, {".ids"}, ["inputs", "jobs"])
    return run_worker("ifc_worker.py", source, rules)


@mcp.tool()
def validate_glb(path: str) -> dict:
    """Validate an embedded binary glTF file from inputs/ or jobs/ with Khronos glTF Validator."""
    source = project_file(path, {".glb"}, ["inputs", "jobs"])
    result = subprocess.run([str(NODE), str(HERE / "validate_glb.cjs"), str(source)],
                            capture_output=True, check=True, timeout=180)
    return json.loads(result.stdout)


if __name__ == "__main__":
    mcp.run()

