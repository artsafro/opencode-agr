"""new-case: fresh stdio checks for AGR's read-only FBX source-index adapter."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from time import perf_counter
import unittest
from unittest.mock import patch

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from tools import agr_workflow as workflow

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "C:/Users/artsafro/.AGR-pilot-live/.venv/Scripts/python.exe"
G22 = os.environ.get("AGR_TEST_G22_COPY", "")
G22_SHA = "d8ff8746394747c5a23030273a5308e63075a6d5f7dbfea1fd2b273f8957d037"


def call_index(**kwargs):
    async def call():
        server = StdioServerParameters(command=PYTHON, args=["-B", "-I", str(ROOT / "tools/agr_workflow.py")], cwd=str(ROOT))
        async with stdio_client(server) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                assert any(tool.name == "inspect_fbx" for tool in (await client.list_tools()).tools)
                return await client.call_tool("inspect_fbx", kwargs)
    async def bounded():
        with anyio.fail_after(45):
            return await call()
    return anyio.run(bounded)


def unpack(result):
    assert not result.isError, result.content
    text = result_text(result)
    assert len(text.encode("utf-8")) <= 12_000
    return json.loads(text)


def result_text(result):
    item = result.content[0]
    assert isinstance(item, TextContent), item
    return item.text


class SourceIndexTest(unittest.TestCase):
    @unittest.skipUnless(G22, "set AGR_TEST_G22_COPY to the separately staged Revit FBX")
    def test_g22_index(self):
        path = (ROOT / G22).resolve(strict=True)
        with path.open("rb") as source:
            self.assertEqual(hashlib.file_digest(source, "sha256").hexdigest(), G22_SHA)
        started = perf_counter()
        raw = call_index(source=str(path), limit=12)
        elapsed = perf_counter() - started
        result = unpack(raw)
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
        self.assertEqual(result["sample"], [])
        self.assertEqual(result["match_count"], 64167)
        with path.open("rb") as source:
            self.assertEqual(hashlib.file_digest(source, "sha256").hexdigest(), G22_SHA)
        receipt = Path(result["index_file"]).with_name("stdio-result.json")
        with receipt.open("x", encoding="utf-8") as log:
            json.dump({"request": {"name": "inspect_fbx", "arguments": {"source": str(path), "limit": 12}},
                       "elapsed_s": elapsed, "response_text_bytes": len(result_text(raw).encode("utf-8")),
                       "response": raw.model_dump(mode="json")}, log, ensure_ascii=False, indent=2)
        print(f"G22 MCP receipt: {receipt}; {elapsed:.3f} s, {len(result_text(raw).encode('utf-8'))} bytes")

    @unittest.skipUnless(G22, "requires the staged Revit FBX")
    def test_g22_match_and_repeat(self):
        query = "Прямоугольный импост 50х100"
        args = dict(source=G22, name_contains=query, offset=1, limit=1)
        first, second = (unpack(call_index(**args)) for _ in range(2))
        self.assertNotEqual(first["index_file"], second["index_file"])
        self.assertEqual(first["sample"], second["sample"])
        receipt = json.loads(Path(first["index_file"]).read_text(encoding="utf-8"))
        matches = [row for row in receipt["objects"] if query.casefold() in row["name"].casefold()]
        self.assertEqual(first["match_count"], 2533)
        self.assertEqual(first["match_count"], len(matches))
        self.assertEqual(first["sample"][0]["model_id"], matches[1]["model_id"])
        self.assertEqual(first["sample_next_offset"], 2)
        self.assertEqual(first["coverage"]["total"], 64167)
        self.assertEqual(len(first["sample"]), 1)

    def test_reject_unmeasured_z(self):
        result = call_index(source="no-file-needed.fbx", z_min=1)
        self.assertTrue(result.isError)
        self.assertIn('mode="geometry"', result_text(result))
        result = call_index(source="no-file-needed.fbx", mode="geometry", z_min=1, z_max=1)
        self.assertTrue(result.isError)
        self.assertIn("Invalid page or Z interval", result_text(result))
        for boundary in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(boundary=boundary), self.assertRaisesRegex(ValueError, "Invalid page or Z interval"):
                workflow.inspect_fbx("no-file-needed.fbx", z_min=boundary, mode="geometry")

    def test_empty_input(self):
        candidates = ROOT / "inputs"
        candidates.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=candidates) as temp:
            path = Path(temp) / "empty.fbx"
            for content in (b"", b"; FBX ASCII not supported by this route"):
                with self.subTest(content=content):
                    path.write_bytes(content)
                    result = call_index(source=str(path))
                    self.assertTrue(result.isError)
                    self.assertIn("source index", result_text(result).casefold())
                    self.assertEqual(path.read_bytes(), content)

    def test_index_receipt(self):
        # Fault injection at the CLI boundary; the real shared reader has independent parser tests.
        cache = ROOT / ".agr-cache"
        cache.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            root = Path(tmp).resolve()
            source = root / "sample.fbx"
            for fault, expected in ((None, None), ("missing", "without a usable receipt"),
                                    ("failed", "returned 2"), ("stale", "identity"),
                                    ("change", "changed during inspection"), ("coverage", "coverage"),
                                    ("duplicate", "duplicated"), ("truncated", "geometry_id"),
                                    ("format", "Unsupported")):
                with self.subTest(fault=fault):
                    source.write_bytes(b"input")
                    def produce(args, **kwargs):
                        self.assertEqual(kwargs["timeout"], 30)
                        self.assertEqual(args[-2:], ["--inventory-limit", "2"])
                        rows = [{"model_id": str(i), "name": f"Shared [100{i}]", "fbx_type": "Mesh",
                                 "geometry_id": "100", "parent": None,
                                 "declared_vertex_count": 3, "declared_polygon_index_count": 3}
                                for i in (1, 2)]
                        receipt = {"source": {"path": str(source), "sha256": workflow.sha(source), "bytes": 5},
                                   "format": workflow.INDEX_FORMAT, "fbx_version": 7700, "python": "3.14.7",
                                   "geometry_payloads_validated": False, "objects": rows,
                                   "coverage": {"scope": "binary_fbx_mesh_model_records", "order": "name_then_model_id",
                                                "limit": 2, "total": 3, "returned": 2, "omitted_by_limit": 1,
                                                "non_mesh_models": 0, "complete": False}}
                        if fault == "stale":
                            receipt["source"]["sha256"] = "0" * 64
                        if fault == "change":
                            source.write_bytes(b"other")  # same size, different SHA
                        if fault == "coverage":
                            receipt["coverage"]["complete"] = True
                        if fault == "duplicate":
                            rows[1]["model_id"] = rows[0]["model_id"]
                        if fault == "truncated":
                            del rows[1]["geometry_id"]
                        if fault == "format":
                            receipt["format"] = "fbx_structure/1"
                        if fault != "missing":
                            with Path(args[-3]).open("x", encoding="utf-8") as output:
                                json.dump(receipt, output)
                        return subprocess.CompletedProcess(args, 2 if fault == "failed" else 0, b"", b"")

                    with (patch.object(workflow, "ROOT", root), patch.object(workflow, "INDEX_ROW_LIMIT", 2),
                          patch.object(workflow.subprocess, "run", side_effect=produce)):
                        if expected:
                            with self.assertRaisesRegex(ValueError, expected):
                                workflow.inspect_source_index(source, "Shared", 0, 80)
                        else:
                            report = workflow.inspect_source_index(source, "Shared", 0, 80)
                            self.assertEqual(report["coverage"]["omitted_by_limit"], 1)
                            self.assertIs(report["match_count_exact"], False)
                            self.assertEqual(report["match_count"], 2)
                            self.assertEqual(report["name_groups"]["top"], [{"label": "Shared", "count": 2}])
                    self.assertEqual(source.read_bytes(), b"other" if fault == "change" else b"input")


if __name__ == "__main__":
    unittest.main()
