"""new-case: replay the Step 0 bootstrap through an isolated OpenCode MCP stdio server."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from test_stage_sheet_mcp import BLENDER, PYTHON, ROOT, SERVER
from dt_ai.intake.scene_prepare import DUMP_SCRIPT

JOB = "g22-oks-vpm-v002"  # L16 arguments only; the inputs below are not G22.
SOURCE = "inputs/Копия с пробелом.fbx"
INPUT = "stage-sheet-input.json"
DUMP = "stage-sheet-dump.json"
CONFIG = "stage-sheet.json"
FONT = str(Path(os.environ["SystemRoot"]) / "Fonts" / "arial.ttf")
PREPARE = {"stage": "0", "prepare_source": SOURCE}


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.fixture(scope="module")
def native_fixture(tmp_path_factory):
    root = tmp_path_factory.mktemp("synthetic-source")
    source = root / "source.fbx"
    script = root / "make.py"
    script.write_text("import bpy\n"
                      "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                      "for idx, center, half in [(1,(0,-5,1),(5,.1,1)),(2,(0,5,1),(5,.1,1)),\n"
                      "                          (3,(-5,0,1),(.1,5,1)),(4,(5,0,1),(.1,5,1)),\n"
                      "                          (6,(0,-5,5),(5,.1,1))]:\n"
                      "    bpy.ops.mesh.primitive_cube_add(size=2, location=center)\n"
                      "    bpy.context.object.scale = half\n"
                      "    bpy.context.object.name = f'Базовая стена ADSK_Наружная_уте_{idx:07x}'\n"
                      "bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, -.1))\n"
                      "bpy.context.object.scale = (5, 5, .1)\n"
                      "bpy.context.object.name = 'Перекрытие ADSK_Перекрытие_Плит_0000005'\n"
                      f"bpy.ops.export_scene.fbx(filepath={str(source)!r})\n", encoding="utf-8")
    command = [str(BLENDER), "-b", "--factory-startup", "--disable-autoexec", "--offline-mode",
               "--python-exit-code", "1", "--python"]
    dump = root / "dump.json"
    for args in ([str(script)], [str(DUMP_SCRIPT), "--", str(source), str(dump)]):
        result = subprocess.run([*command, *args], capture_output=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(dump.read_bytes())
    assert data["sha256"] == checksum(source) and len(data["objects"]) == 6
    return source, dump


@pytest.fixture
def sandbox(tmp_path):
    root = tmp_path / "project"
    tools = root / "tools"
    tools.mkdir(parents=True)
    shutil.copy2(ROOT / "tools/agr_workflow.py", tools)
    job = root / "jobs" / JOB
    job.mkdir(parents=True)
    return root, job


@pytest.fixture
def staged(sandbox, native_fixture):
    root, job = sandbox
    source = root / SOURCE
    source.parent.mkdir()
    shutil.copy2(native_fixture[0], source)
    dump = job / DUMP
    shutil.copy2(native_fixture[1], dump)
    data = {"schema": "opencode-stage-sheet-input/1", "source_sha256": checksum(source),
            "dump_sha256": checksum(dump), "section": "Synthetic section A",
            "floor_z_m": [-0.21, 2.1], "coverage": "complete-section-at-floor-z",
            "scope_evidence": "Synthetic fixture: four ground-floor walls and slab; upper wall excluded."}
    write(job / INPUT, data)
    return root, job, data


def call(root, **arguments):
    args = {"job": JOB, **arguments}
    settings = StdioServerParameters(command=PYTHON, args=[*SERVER["command"][1:-1],
        str(root / "tools/agr_workflow.py")], cwd=str(root), env=SERVER["environment"])

    async def run():
        with anyio.fail_after(60):
            async with stdio_client(settings) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                return await client.call_tool("stage_sheet", args)

    result = anyio.run(run)
    with (root.parent / "calls.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"tool": "agrpilot_stage_sheet", "arguments": args,
                              "result": result.model_dump(mode="json", by_alias=True)}, ensure_ascii=False) + "\n")
    return result


def rejected(result, message):
    assert result.isError, result.content
    text, = result.content
    assert text.type == "text" and message in text.text, result.content


def snapshot(root):
    return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


def test_replays_turn_07_l16_without_writing(sandbox):
    root, job = sandbox
    before = snapshot(root)
    rejected(call(root, stage="3", plan_only=False),
             f"exit 2): ERROR: Нет входного файла: {job / CONFIG}")
    assert snapshot(root) == before


def test_bootstrap_and_consume_with_shared_cli(staged):
    root, job, inputs = staged
    gate = job / "gate1"
    gate.mkdir()
    (gate / "confirmation.json").write_bytes(b"existing synthetic confirmation sentinel")
    before = snapshot(root)
    result = call(root, **PREPARE)
    assert not result.isError, result.content
    text, = result.content
    assert text.type == "text"
    prepared = json.loads(text.text)
    assert prepared == {"status": "prepared", "config": str(job / CONFIG),
                        "config_sha256": checksum(job / CONFIG), "input_sha256": checksum(job / INPUT),
                        "scope": inputs, "step0_accepted": False}
    cfg = json.loads((job / CONFIG).read_bytes())
    assert cfg == {"source": str(root / SOURCE), "dump": DUMP, "floor_z_m": inputs["floor_z_m"], "font": FONT}
    after = snapshot(root)
    assert after.keys() - before.keys() == {(job / CONFIG).relative_to(root)}
    assert {key: after[key] for key in before} == before
    rejected(call(root, **PREPARE), "will not replace")
    rejected(call(root, stage="3", plan_only=False), "plan_only=true")
    assert snapshot(root) == after

    sheet = call(root, stage="3", plan_only=True)
    assert not sheet.isError, sheet.content
    metadata, png = sheet.content
    data = json.loads(metadata.text)
    provenance = json.loads(Path(data["receipt"]).read_bytes())
    assert provenance["inputs"]["source"] == inputs["source_sha256"]
    assert provenance["inputs"]["dump"] == inputs["dump_sha256"]
    assert provenance["inputs"]["config"] == prepared["config_sha256"]
    assert (data["stage"], data["requested_stage"], data["status"]) == ("0", "3", "proposed")
    assert data["scope_z_m"] == cfg["floor_z_m"] and data["objects"] == 5
    dropped, = data["dropped"]
    assert dropped["reason"] == "outside_requested_floor" and dropped["name"].endswith("0000006")
    assert png.mimeType == "image/png"
    assert base64.b64decode(png.data, validate=True) == Path(data["png"]).read_bytes()
    assert data["sha256"] == checksum(Path(data["png"]))
    rendered = snapshot(root)
    assert {key: rendered[key] for key in after} == after


@pytest.mark.parametrize(("change", "diagnostic"), [
    ("missing", "stage-sheet-input.json"), ("no-dump", "stage-sheet-dump.json"),
    ("empty", "trusted stage-sheet input"), ("partial", "coverage"),
    ("unsupported", "schema"), ("unknown-key", "unknown"), ("no-section", "section"),
    ("no-evidence", "scope_evidence"), ("bad-source-sha", "source SHA-256"),
    ("bad-dump-sha", "dump SHA-256"), ("nan", "Nonfinite"), ("inf", "Nonfinite"),
    ("at-threshold", "floor_z_m"), ("outside", "project's inputs"),
    ("input-alias", "linked"), ("output-alias", "will not replace"),
    ("duplicated", "Повтор имени"), ("stale-dump", "Дамп неполон или устарел"),
])
def test_unverified_input_never_writes(staged, change, diagnostic):
    root, job, inputs = staged
    args = PREPARE.copy()
    receipt, dump = job / INPUT, job / DUMP
    if change == "missing":
        receipt.unlink()
    elif change == "no-dump":
        dump.unlink()
    elif change == "outside":
        shutil.copy2(root / SOURCE, root / "outside.fbx")
        args["prepare_source"] = "outside.fbx"
    elif change == "input-alias":
        os.link(root / SOURCE, root / "inputs/other.fbx")
    elif change == "output-alias":
        os.link(receipt, job / CONFIG)
    else:
        if change == "empty":
            inputs = {}
        elif change == "partial":
            inputs["coverage"] = "partial"
        elif change == "unsupported":
            inputs["schema"] = "fbx_selected_geometry/1"
        elif change == "unknown-key":
            inputs["extra"] = "not understood"
        elif change == "no-section":
            inputs["section"] = " "
        elif change == "no-evidence":
            del inputs["scope_evidence"]
        elif change == "bad-source-sha":
            inputs["source_sha256"] = "0" * 64
        elif change == "bad-dump-sha":
            inputs["dump_sha256"] = "0" * 64
        elif change in {"nan", "inf", "at-threshold"}:
            inputs["floor_z_m"] = [0, {"nan": float("nan"), "inf": float("inf"), "at-threshold": 0}[change]]
        else:
            data = json.loads(dump.read_bytes())
            if change == "duplicated":
                data["objects"].append(data["objects"][0])
            else:
                data["sha256"] = "0" * 64
            write(dump, data)
            inputs["dump_sha256"] = checksum(dump)
        write(receipt, inputs)
    before = snapshot(root)
    rejected(call(root, **args), diagnostic)
    assert snapshot(root) == before
    assert not list(root.rglob("*.png"))


@pytest.mark.parametrize(("change", "diagnostic"), [
    (SOURCE, "source SHA-256"), (DUMP, "dump SHA-256"), (INPUT, "stage-sheet-input.json"),
    ("missing-both", "stage-sheet-input.json"), (CONFIG, "does not match"),
])
def test_stale_managed_config_refuses_render(staged, change, diagnostic):
    root, job, _ = staged
    prepared = call(root, **PREPARE)
    assert not prepared.isError, prepared.content
    if change in (INPUT, "missing-both"):
        (job / INPUT).unlink()
        if change == "missing-both":
            (job / DUMP).unlink()
    elif change == CONFIG:
        write(job / CONFIG, {"source": str(root / SOURCE)})
    else:
        path = (root / change) if change == SOURCE else (job / change)
        path.write_bytes(path.read_bytes() + b" ")
    before = snapshot(root)
    rejected(call(root, stage="0", plan_only=True), diagnostic)
    assert snapshot(root) == before


def test_busy_source_is_refused_then_retry_succeeds(staged):
    root, job, _ = staged
    before = snapshot(root)
    with (root / SOURCE).open("r+b"):
        rejected(call(root, **PREPARE), "close its writer and retry")
        assert snapshot(root) == before
    assert not call(root, **PREPARE).isError
    assert (job / CONFIG).is_file()


def test_competing_bootstraps_publish_once_and_leave_foreign_temp_alone(staged):
    root, job, _ = staged
    foreign = job / ".stage-bootstrap-occupied"
    foreign.mkdir()
    (foreign / CONFIG).write_bytes(b"foreign temp sentinel")
    before = snapshot(root)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: call(root, **PREPARE), range(2)))
    failed, = [result for result in results if result.isError]
    rejected(failed, "will not replace")
    after = snapshot(root)
    assert after.keys() - before.keys() == {(job / CONFIG).relative_to(root)}
    assert {key: after[key] for key in before} == before
