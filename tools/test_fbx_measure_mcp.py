"""new-case: test selected FBX geometry at the fresh MCP stdio boundary."""
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import subprocess
import tempfile
from time import perf_counter

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "opencode.jsonc").read_text(encoding="utf-8"))["mcp"]["servers"]["agrpilot"]
PILOT = Path(os.environ.get("AGR_FBX_MEASURE_PILOT_ROOT", Path(CONFIG["cwd"]).parent / ".AGR-pilot-live"))
CLI = PILOT / "tools/blender/fbx_structure.py"
G22 = os.environ.get("AGR_TEST_G22_COPY")
G22_SHA = "d8ff8746394747c5a23030273a5308e63075a6d5f7dbfea1fd2b273f8957d037"


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def make_index(source, folder, limit=2):
    target = folder / "index.json"
    subprocess.run([CONFIG["command"][0], "-B", "-I", str(CLI), str(source), str(target),
                    "--inventory-limit", str(limit)], check=True, capture_output=True, timeout=30)
    return target


def measure(source, index, *selections):
    async def call():
        settings = StdioServerParameters(command=CONFIG["command"][0],
            args=[*CONFIG["command"][1:-1], str(ROOT / "tools/agr_workflow.py")], cwd=str(ROOT),
            env={**CONFIG["environment"], "AGR_FBX_MEASURE_PILOT_ROOT": str(PILOT)})
        with anyio.fail_after(90):
            async with stdio_client(settings) as (reader, writer):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    tools = {tool.name for tool in (await client.list_tools()).tools}
                    assert "measure_fbx_selected" in tools
                    results = []
                    for ids in selections:
                        start = perf_counter()
                        result = await client.call_tool("measure_fbx_selected", {
                            "source": str(source), "index_file": str(index), "model_ids": ids})
                        results.append((result, perf_counter() - start))
                    return results
    return anyio.run(call)


@pytest.fixture
def specimen():
    # Reuse the merged reader's independent fixture generator, not its parser.
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(PILOT / "tests/parts"))
        build = import_module("test_fbx_selected_geometry").specimen
        for name in ("inputs", ".agr-cache"):
            (ROOT / name).mkdir(exist_ok=True)
        with (tempfile.TemporaryDirectory(dir=ROOT / "inputs") as copies,
              tempfile.TemporaryDirectory(prefix="source-index-", dir=ROOT / ".agr-cache") as reports):
            def create(issue=None):
                source = Path(copies) / "copy.fbx"
                source.write_bytes(build(7700, issue=issue))
                return source, make_index(source, Path(reports))
            yield create


def payload(result):
    assert not result.isError, result.content
    assert len(result.content[0].text.encode("utf-8")) < 20_000
    return json.loads(result.content[0].text)


def test_selected_geometry_and_repeat(specimen):
    source, index = specimen()
    ordered = ["30", "20"]
    before = sha(source), sha(index)
    results = [payload(result) for result, _ in measure(source, index, ordered, ordered)]
    assert results[0]["measurement_file"] != results[1]["measurement_file"]
    for result in results:
        assert result["status"] == "measured" and result["step0_accepted"] is False
        assert result["frame"]["coordinate_unit"] == "m"
        assert [r["model_id"] for r in result["objects"]] == ordered
        assert result["objects"][0]["bounds_m"]["min"] == pytest.approx([2.25, 5, 7.5])
        receipt = Path(result["measurement_file"])
        assert sha(receipt) == result["measurement_sha256"]
        full = json.loads(receipt.read_bytes())
        assert [r["model_id"] for r in full["objects"]] == ordered
        assert all(r["polygons"] == [[0, 1, 2]] for r in full["objects"])
        assert (full["source"]["sha256"], full["index"]["sha256"]) == before
    assert (sha(source), sha(index)) == before


def test_invalid_selection_and_reset(specimen):
    source, index = specimen()
    cases = [[], ["20", "20"], ["20", "999"], ["020"], ["NaN"], ["Infinity"], [20],
             ["--help"], ["20\n"], [str(i) for i in range(1, 33)]]
    results = measure(source, index, *cases, ["20"])
    for case, (result, _) in zip(cases, results[:-1], strict=True):
        assert result.isError, case
    assert "999" in results[2][0].content[0].text
    assert payload(results[-1][0])["coverage"]["measured"] == 1


def test_stale_and_incomplete_evidence(specimen):
    source, index = specimen("pivot")
    before = source.read_bytes(), index.read_bytes()
    (partial, _), (valid, _) = measure(source, index, ["20", "30"], ["20"])
    assert partial.isError and "partial" in partial.content[0].text and "30" in partial.content[0].text
    assert payload(valid)["status"] == "measured"
    alias = index.with_name("alias.json")
    os.link(index, alias)
    assert measure(source, alias, ["20"])[0][0].isError
    assert measure(index, index, ["20"])[0][0].isError
    assert (source.read_bytes(), index.read_bytes()) == before
    for replacement in (b"", b'{"format":', b'{"format": "other"}',
                        before[1].replace(sha(source).encode(), b"0" * 64),
                        before[1].replace(b'"geometry_id": "10"', b'"geometry_id": "11"', 1)):
        assert replacement != before[1]
        index.write_bytes(replacement)
        assert measure(source, index, ["20"])[0][0].isError
        assert (source.read_bytes(), index.read_bytes()) == (before[0], replacement)
    index.write_bytes(before[1])
    assert payload(measure(source, index, ["20"])[0][0])["status"] == "measured"


@pytest.mark.skipif(not G22, reason="set AGR_TEST_G22_COPY to the separately staged Revit FBX")
def test_g22_same_sha():
    assert G22 is not None
    source = (ROOT / G22).resolve(strict=True)
    assert sha(source) == G22_SHA
    (ROOT / ".agr-cache").mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="source-index-", dir=ROOT / ".agr-cache"))
    index = make_index(source, folder, limit=100_000)
    index_sha = sha(index)
    ids = ["2312963204976", "2314248772928", "2314248956928", "2312656961360"]
    [(raw, elapsed)] = measure(source, index, ids)
    result = payload(raw)
    assert result["status"] == "measured" and result["step0_accepted"] is False
    assert result["frame"]["space"] == "fbx_world" and result["frame"]["coordinate_unit"] == "m"
    assert (result["coverage"]["total"], result["coverage"]["measured"]) == (64167, 4)
    assert [row["model_id"] for row in result["objects"]] == ids
    geometry = Path(result["measurement_file"])
    full = json.loads(geometry.read_bytes())
    assert all(row["polygons"] and row["vertices_m"] for row in full["objects"])
    assert sha(geometry) == result["measurement_sha256"]
    assert full["index"]["sha256"] == sha(index) == index_sha
    assert full["source"]["sha256"] == sha(source) == G22_SHA
    log = geometry.with_name("stdio-result.json")
    with log.open("x", encoding="utf-8") as handle:
        json.dump({"elapsed_s": elapsed, "request": {"source": str(source), "index_file": str(index), "model_ids": ids},
                   "response": raw.model_dump(mode="json")}, handle, ensure_ascii=False, indent=2)
    print(f"G22 fresh stdio: {elapsed:.3f}s, 4/64167; {log}")
