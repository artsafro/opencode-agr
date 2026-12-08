"""Issue #11: run the installed shared AGR CLI through a fresh MCP stdio server."""
import base64
import hashlib
import io
import json
import os
import subprocess
import tempfile
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

import agr_workflow
import opencode_decision
from dt_ai.intake.stage_sheet import current_gate1

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "opencode.jsonc").read_text(encoding="utf-8"))
SERVER = CONFIG["mcp"]["servers"]["agrpilot"]
PYTHON = SERVER["command"][0]
BLENDER = Path(CONFIG["mcp"]["servers"]["agrtools"]["environment"]["AGR_BLENDER"])


def call_stage_sheet(job, stage):
    async def call():
        settings = StdioServerParameters(command=PYTHON,
            args=[*SERVER["command"][1:-1], str(ROOT / "tools/agr_workflow.py")],
            cwd=str(ROOT), env=SERVER["environment"])
        with anyio.fail_after(120):
            async with stdio_client(settings) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                tools = {tool.name for tool in (await client.list_tools()).tools}
                assert "stage_sheet" in tools
                assert "record_stage_reply" not in tools
                return await client.call_tool("stage_sheet", {"job": job, "stage": stage, "plan_only": True})
    return anyio.run(call)


@pytest.fixture
def job():
    jobs = ROOT / "jobs"
    jobs.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="StageSheet-", dir=jobs) as folder:
        yield Path(folder)


def test_stage_sheet_reports_real_cli_failure_without_png(job):
    result = call_stage_sheet(job.name, "0")
    assert result.isError
    error, = result.content
    assert error.type == "text"
    assert "exit 2" in error.text
    assert "Нет входного файла:" in error.text
    assert "stage-sheet.json" in error.text
    assert not (job / "stage-sheets").exists()


def test_stage_sheet_returns_the_exact_shared_png(job):
    assert CONFIG["media"]["image"]["auto_resize"] is False
    policy = {row["action"]: row["effect"] for row in CONFIG["policies"]
              if row["resource"] == "agrpilot_stage_sheet:*"}
    assert policy == {"tool.use": "allow"}
    source = job / "Копия с пробелом.fbx"
    script = job / "make_fixture.py"
    script.write_text("import bpy\n"
                      "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
                      "for idx, center, half in [(1,(0,-5,1),(5,.1,1)),(2,(0,5,1),(5,.1,1)),\n"
                      "                          (3,(-5,0,1),(.1,5,1)),(4,(5,0,1),(.1,5,1))]:\n"
                      "    bpy.ops.mesh.primitive_cube_add(size=2, location=center)\n"
                      "    bpy.context.object.scale = half\n"
                      "    bpy.context.object.name = f'Базовая стена ADSK_Наружная_уте_{idx:07x}'\n"
                      "bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, -.1))\n"
                      "bpy.context.object.scale = (5, 5, .1)\n"
                      "bpy.context.object.name = 'Перекрытие ADSK_Перекрытие_Плит_0000005'\n"
                      f"bpy.ops.export_scene.fbx(filepath={str(source)!r})\n", encoding="utf-8")
    subprocess.run([str(BLENDER), "-b", "--factory-startup", "--disable-autoexec", "--offline-mode",
                    "--python-exit-code", "1", "--python", str(script)],
                   check=True, timeout=60, capture_output=True)
    config = job / "stage-sheet.json"
    original_config = json.dumps({"source": source.name, "font": "C:/Windows/Fonts/arial.ttf"},
                                 ensure_ascii=False).encode()
    config.write_bytes(original_config)
    raw_source = source.read_bytes()

    # With no accepted split the owner returns stage 0, even when stage 3 was requested.
    result = call_stage_sheet(job.name, "3")
    assert not result.isError, result.content
    text, image = result.content
    assert text.type == "text" and image.type == "image"
    assert image.mimeType == "image/png"
    data = json.loads(text.text)
    raw = base64.b64decode(image.data, validate=True)
    assert raw == Path(data["png"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == data["sha256"]
    with Image.open(io.BytesIO(raw)) as picture:
        assert picture.format == "PNG" and "Что оценить" in picture.info["review_caption"]
        picture.verify()
    receipt = json.loads(Path(data["receipt"]).read_bytes())
    assert receipt["inputs"]["source"] == hashlib.sha256(raw_source).hexdigest()
    assert (data["stage"], data["requested_stage"], data["status"]) == ("0", "3", "proposed")
    assert config.read_bytes() == original_config and source.read_bytes() == raw_source
    assert not (job / "gate1").exists()

    # Exercise the documented operator-only decision path, not a model-supplied approval.
    def record(stage, sheet_hash):
        return subprocess.run([PYTHON, "-BI", "-X", "utf8", "-m", "dt_ai.cli.agr", "stage-decision",
                               str(job), stage, "--sheet", sheet_hash, "--receipt", data["receipt"],
                               "--text", "принимаю", "--who", "synthetic-test-operator", "--session",
                               "ses_Synthetic", "--source", "opencode"],
                              capture_output=True, encoding="utf-8", timeout=30, check=False)

    for stage, sheet_hash in (("3", data["sha256"]), ("0", "0" * 64)):
        rejected = record(stage, sheet_hash)
        assert rejected.returncode == 2, rejected.stdout
        assert "не соответствует этапу" in rejected.stderr
    decision_file = job / "stage-sheets/split-decision.json"
    assert not decision_file.exists()
    reply = record(data["stage"], data["sha256"])
    assert reply.returncode == 0, reply.stderr
    decision = json.loads(decision_file.read_bytes())
    assert decision == json.loads(reply.stdout)
    assert (decision["sheet_sha256"], decision["session"], decision["text"], decision["status"]) == (
        data["sha256"], "ses_Synthetic", "принимаю", "local")
    assert not (job / "gate1").exists()
    print(f"{len(raw)} inline PNG bytes; SHA-256 {data['sha256']}; actual stage {data['stage']}")


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def prepare_stage3(job):
    # Stage 3 plans against an accepted split and does not load geometry.
    source = job / "identity-only.fbx"
    source.write_bytes(b"synthetic Step 3 source identity (not geometry)")
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    layer, name, family = "01_ТЕЛО", "Wall_01", "Стена"
    split = job / "split.json"
    write_json(split, dict(schema="agr-oks-split/1", status="accepted", object="Synthetic",
                          scene_sha256=sha, approval_ref="Synthetic split fixture", layers=[layer],
                          objects=[dict(name=name, layer=layer, family=family)]))
    write_json(job / "recipe.json", dict(schema="agr-oks-modelling-recipe/1", profile="vpm",
        split_sha256=hashlib.sha256(split.read_bytes()).hexdigest(), simplification_cm=7,
        simplification="Synthetic", typical_floors="Synthetic", comparison="Synthetic",
        expected_triangles=1000, planning_ceiling_triangles=150000,
        rows=[dict(layer=layer, family=family, representation="geometry", reason="Synthetic")]))
    budget = {"vpm": 100, "npm": 100}
    write_json(job / "parts.json", dict(object_id="Synthetic", synthetic=True, source_tier="A",
        sources=[dict(kind="synthetic", reference=source.name, sha256=sha)], triangle_budget=budget,
        parts=[dict(id="WALL_01", part_class="wall", sources=[dict(kind="object", reference=name)],
                    operation="keep", triangle_budget=budget)]))
    write_json(job / "request.json", dict(scenario="oks-vpm", stage="body", goal="control_copy",
                                        request_text="Сделать только контрольную копию"))
    write_json(job / "stage-sheet.json", dict(source=source.name, split=split.name, recipe="recipe.json",
        font="C:/Windows/Fonts/arial.ttf", parts="parts.json", request="request.json"))


def test_stage3_records_only_the_current_verbatim_session_reply(job, monkeypatch, subtests):
    prepare_stage3(job)

    def render():
        result = call_stage_sheet(job.name, "3")
        assert not result.isError, result.content
        text, picture = result.content
        assert picture.type == "image" and picture.mimeType == "image/png"
        data = json.loads(text.text)
        assert data["stage"] == "3"
        return data, picture.data

    data, png = render()
    other, other_png = render()
    assert data["sha256"] != other["sha256"]
    session, reply_id, quote = "ses_SyntheticStage3", "msg_reply", "Принимаю!"

    def transcript(shown, bytes_b64, reply=quote):
        return {"info": {"id": session, "location": {"directory": str(ROOT)}}, "messages": [
            {"type": "user", "id": "msg_request", "text": "Покажи план", "files": []},
            {"type": "assistant", "id": "msg_tool", "finish": "tool-calls", "content": [
                {"type": "tool", "id": "call_stage_sheet", "name": "agrpilot_stage_sheet", "state": {
                    "status": "completed", "input": {"job": job.name, "stage": "3"}, "content": [
                        {"type": "text", "text": json.dumps(shown)},
                        {"type": "file", "mime": "image/png", "uri": "data:image/png;base64," + bytes_b64},
                    ]}},
            ]},
            {"type": "assistant", "id": "msg_show", "finish": "stop", "content": [
                {"type": "text", "text": f"Принимаете этот лист?\nAGR_STAGE_SHEET_SHA256: {shown['sha256']}"},
            ]},
            {"type": "user", "id": reply_id, "text": reply, "files": []},
        ]}

    def snapshot():
        return {p.relative_to(job): p.read_bytes() for p in (job / "gate1").rglob("*") if p.is_file()}

    def record(session_id=session, text=quote):
        return agr_workflow.record_stage_reply(job.name, "3", data["sha256"], data["receipt"], session_id, text)

    monkeypatch.setattr(opencode_decision, "export_session", lambda *_: transcript(data, png), raising=False)
    with subtests.test("wrong session"):
        with pytest.raises(ValueError, match="different OpenCode session"):
            record("ses_NotTheShownSession")
        assert not snapshot()

    with subtests.test("nonexistent session, actual CLI"):
        monkeypatch.undo()
        refused = subprocess.run([PYTHON, "-BI", "-X", "utf8", "tools/agr_workflow.py", "record-stage-reply",
                                  job.name, "3", "--sheet", data["sha256"], "--receipt", data["receipt"],
                                  "--session", "ses_AbsentForStageSheetTest", "--quote", quote], cwd=ROOT,
                                 capture_output=True, encoding="utf-8", timeout=45, check=False)
        assert refused.returncode == 2 and not refused.stdout
        assert "Cannot read the OpenCode session" in refused.stderr
        assert not snapshot()

    substituted = transcript(data, png)
    substituted["messages"][1]["content"].append({"type": "tool", "name": "agrpilot_parts_preview", "state": {
        "status": "completed", "content": [{"type": "file", "mime": "image/png",
                                            "uri": "data:image/png;base64," + other_png}],
    }})
    attached_reply = transcript(data, png)
    attached_reply["messages"][-1]["files"] = [
        {"source": {"type": "inline"}, "mime": "image/png", "data": other_png},
    ]
    for label, exported, hint in [
        ("other shown sheet", transcript(other, other_png), "exact outstanding sheet"),
        ("different attached bytes", transcript(data, other_png), "exact outstanding sheet"),
        ("second image in the same turn", substituted, "exact outstanding sheet"),
        ("reply with another sheet attached", attached_reply, "plain-text reply without attachments"),
        ("different verbatim reply", transcript(data, png, "Отклоняю"), "verbatim user reply"),
    ]:
        with subtests.test(label):
            monkeypatch.setattr(opencode_decision, "export_session", lambda *_, d=exported: d, raising=False)
            with pytest.raises(ValueError, match=hint):
                record()
            assert not snapshot()

    monkeypatch.setattr(opencode_decision, "export_session", lambda *_: transcript(data, png), raising=False)
    confirmation = record()
    assert confirmation == json.loads((job / "gate1/confirmation.json").read_bytes())
    assert confirmation["status"] == "local" and confirmation["project_ref"] is None
    assert (confirmation["sheet_sha256"], confirmation["text"], confirmation["who"]) == (
        data["sha256"], quote, os.getlogin())
    sidecar, = (job / "gate1").glob("session-*.json")
    assert json.loads(sidecar.read_bytes())["session"] == session
    assert not current_gate1(job, data["sha256"], receipt=data["receipt"])

    before = snapshot()
    for label, exported, hint in [
        ("other shown sheet after valid reply", transcript(other, other_png), "exact outstanding sheet"),
        ("reply with another sheet after valid reply", attached_reply, "plain-text reply without attachments"),
    ]:
        with subtests.test(label):
            monkeypatch.setattr(opencode_decision, "export_session", lambda *_, d=exported: d)
            with pytest.raises(ValueError, match=hint):
                record()
            assert snapshot() == before
