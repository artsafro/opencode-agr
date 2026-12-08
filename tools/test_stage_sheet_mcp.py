"""Issue #11: run the installed shared AGR CLI through a fresh MCP stdio server."""
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image
import pytest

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
            async with stdio_client(settings) as (reader, writer):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    assert "stage_sheet" in {tool.name for tool in (await client.list_tools()).tools}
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
                              capture_output=True, encoding="utf-8", timeout=30)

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
