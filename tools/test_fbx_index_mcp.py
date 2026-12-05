"""new-case: fresh stdio checks for AGR's read-only FBX source-index adapter."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "C:/Users/artsafro/.AGR-pilot-live/.venv/Scripts/python.exe"
G22 = os.environ.get("AGR_TEST_G22_COPY")
G22_SHA = "d8ff8746394747c5a23030273a5308e63075a6d5f7dbfea1fd2b273f8957d037"


def call_index(**kwargs):
    async def call():
        server = StdioServerParameters(command=PYTHON, args=["-B", "-I", str(ROOT / "tools/agr_workflow.py")], cwd=str(ROOT))
        async with stdio_client(server) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                assert any(tool.name == "inspect_fbx" for tool in (await client.list_tools()).tools)
                return await client.call_tool("inspect_fbx", kwargs)
    with_timeout = call

    async def bounded():
        with anyio.fail_after(45):
            return await with_timeout()
    return anyio.run(bounded)


def unpack(result):
    assert not result.isError, result.content
    text = result.content[0].text
    assert len(text.encode("utf-8")) <= 12_000
    return json.loads(text)


class SourceIndexTest(unittest.TestCase):
    @unittest.skipUnless(G22, "set AGR_TEST_G22_COPY to the separately staged Revit FBX")
    def test_g22_index(self):
        path = (ROOT / G22).resolve(strict=True)
        with path.open("rb") as source:
            self.assertEqual(hashlib.file_digest(source, "sha256").hexdigest(), G22_SHA)
        result = unpack(call_index(source=str(path), limit=12))
        self.assertEqual(result["sha256"], G22_SHA)
        self.assertEqual(result["format"], "fbx_source_mesh_index/1")
        self.assertEqual(result["fbx_version"], 7700)
        self.assertRegex(result["python"], r"^3\.\d+\.\d+$")
        self.assertRegex(result["reader_commit"], r"^[0-9a-f]{40}$")
        self.assertIs(result["geometry_payloads_validated"], False)
        self.assertIs(result["step0_accepted"], False)
        self.assertFalse({"triangles", "bounds_m", "levels", "contours"} & result.keys())
        coverage = result["coverage"]
        self.assertEqual((coverage["total"], coverage["returned"], coverage["omitted_by_limit"]), (64167, 64167, 0))
        self.assertIs(coverage["complete"], True)
        self.assertEqual(result["fbx_type_counts"], {"Mesh": 64167})
        labels = {item["label"]: item["count"] for item in result["name_groups"]["top"]}
        self.assertEqual(labels["Прямоугольный импост 50х100"], 2520)
        self.assertEqual(labels["Базовая стена ADSK_Перегородка_ПГП_100"], 3107)
        self.assertEqual(sum(labels.values()) + result["name_groups"]["other_rows"], 64167)
        receipt = Path(result["index_file"])
        self.assertTrue(receipt.is_relative_to(ROOT / ".agr-cache"))
        report = json.loads(receipt.read_text(encoding="utf-8"))
        self.assertEqual(report["coverage"], coverage)
        self.assertEqual(report["source"]["sha256"], G22_SHA)
        self.assertEqual(len({row["model_id"] for row in report["objects"]}), 64167)
        self.assertLessEqual(len(result["sample"]), 12)
        self.assertEqual(result["match_count"], 64167)
        with path.open("rb") as source:
            self.assertEqual(hashlib.file_digest(source, "sha256").hexdigest(), G22_SHA)

    @unittest.skipUnless(G22, "requires the staged Revit FBX")
    def test_g22_match_and_repeat(self):
        args = dict(source=G22, name_contains="Прямоугольный импост 50х100", offset=1, limit=1)
        first, second = (unpack(call_index(**args)) for _ in range(2))
        self.assertNotEqual(first["index_file"], second["index_file"])
        self.assertEqual(first["sample"], second["sample"])
        self.assertEqual(first["match_count"], 2520)
        self.assertEqual(first["coverage"]["total"], 64167)
        self.assertEqual(len(first["sample"]), 1)

    def test_reject_unmeasured_z(self):
        result = call_index(source="no-file-needed.fbx", z_min=1)
        self.assertTrue(result.isError)
        self.assertIn('mode="geometry"', result.content[0].text)

    def test_empty_input(self):
        candidates = ROOT / "inputs"
        candidates.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=candidates) as temp:
            path = Path(temp) / "empty.fbx"
            path.touch()
            result = call_index(source=str(path))
            self.assertTrue(result.isError)
            self.assertIn("source index", result.content[0].text.casefold())


if __name__ == "__main__":
    unittest.main()
