"""Project-local AGR workflow MCP. Approval is deliberately a separate human action."""
import argparse
import base64
import ctypes
import hashlib
import io
import json
import math
import msvcrt
import os
import re
import subprocess
import sys
import tempfile
import uuid
from collections import Counter
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from dt_ai.core.models import PartsList
from mcp.server.fastmcp import Context, FastMCP, Image
from mcp.types import ImageContent, TextContent
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
LIVE = Path("C:/Users/artsafro/.AGR-pilot-live")
BLENDER = Path("C:/Program Files/Blender Foundation/Blender 5.1/blender.exe")
K3 = Path("C:/Users/artsafro/Desktop/!3D viz/!А101/63_4BK_vlad/inbox/new2/STLB-04_AR_K3_FSD.fbx")
FIXTURE = ROOT / "fixtures/synthetic-agr-probe.fbx"
JOBS = ROOT / "jobs"
mcp = FastMCP("agrpilot")


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                     separators=(",", ":")).encode()).hexdigest()


def checkout_sha(root=None):
    # Read the dedicated checkout reference directly; never take an index lock.
    git = (root or LIVE) / ".git"
    ref = (git / "HEAD").read_text().strip()
    if ref.startswith("ref: "):
        name = ref[5:]
        if name != "refs/heads/main":
            raise ValueError("AGR reference clone is not on main")
        if (git / name).is_file():
            ref = (git / name).read_text().strip()
        else:
            ref = next(s.split()[0] for s in (git / "packed-refs").read_text().splitlines()
                       if s.endswith(" " + name))
    if not re.fullmatch("[0-9a-f]{40}", ref):
        raise ValueError("Unrecognized AGR reference commit")
    return ref


def source_file(source):
    aliases = {"K3": K3, "fixture": FIXTURE}
    candidate = aliases.get(source, Path(source))
    if not candidate.is_absolute():
        candidate = ROOT / candidate
    path = candidate.resolve(strict=True)
    if path.suffix.lower() != ".fbx" or not path.is_file():
        raise ValueError("Choose an existing FBX")
    if path not in (K3.resolve(), FIXTURE.resolve()) and not path.is_relative_to((ROOT / "inputs").resolve()):
        raise ValueError("Put the source in this project's inputs folder or use an explicitly registered source")
    return path


def job_dir(job):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", job) or os.path.isreserved(job):
        raise ValueError("Use an ASCII job id beginning with a letter")
    folder = (JOBS / job).resolve()
    if not folder.is_relative_to(JOBS.resolve()):
        raise ValueError("Invalid job directory")
    return folder


@contextmanager
def locked(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ValueError("This job is busy; retry when its current operation completes") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def blender(script, args, cwd, timeout=360):
    cmd = [str(BLENDER), "-b", "--factory-startup", "--disable-autoexec", "--offline-mode", "-t", "2",
           "--python-exit-code", "1", "--python", str(script), "--", *map(str, args)]
    out = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    if out.returncode:
        raise ValueError((out.stdout + out.stderr).decode("utf-8", "replace")[-3200:])


@mcp.tool()
def scene_prepare(job: str, source: str) -> list[TextContent | ImageContent]:
    """Prepare the proposed layer split on a separate scene with AGR scene prepare. Returns the actual review PNG and workspace paths. Embed the PNG in chat using its relative path and ask for visual corrections. Unclassified objects stay in the review layer."""
    path = source_file(source)
    folder = job_dir(job)
    rules = LIVE / "library/scene_layers/revit_layers_v001.json"
    if path == K3.resolve():
        rules = JOBS / "K3-vpm-floor11100-basic/step0-k3-rules-v001.json"
    with locked(folder):
        # Each invocation writes an independent proposal. Failed runs retain CLI diagnostics.
        run = Path(tempfile.mkdtemp(prefix="step0-", dir=folder))
        out = run / "proposed"
        command = [str(LIVE / ".venv/Scripts/agr.exe"), "scene", "prepare", str(path),
                   "--out", str(out), "--rules", str(rules), "--blender", str(BLENDER)]
        result = subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                                env={**os.environ, "PYTHONUTF8": "1"}, timeout=840)
        if result.returncode not in (0, 1) or not (out / "census.json").is_file():
            detail = (result.stdout + result.stderr).decode("utf-8", "replace")[-2500:]
            raise ValueError(f"Scene preparation failed in {run.relative_to(ROOT)}: {detail}")
        census = read(out / "census.json")
        files = {}
        for name in ("sheet.png", "scene_layers.blend", "split_PROPOSED.fbx", "census.md", "census.json"):
            artifact = out / name
            if not artifact.is_file() or not artifact.stat().st_size:
                raise ValueError(f"Scene preparation produced no {name} in {out.relative_to(ROOT)}")
            files[name] = artifact.relative_to(ROOT).as_posix()
        unresolved = len(census["unclassified"])
        if result.returncode != int(unresolved > 0) or census["source_sha256"] != sha(path):
            raise ValueError("Scene preparation status or source digest mismatch")
        review = {"status": "proposed", "source_sha256": census["source_sha256"],
                  "objects": len(census["objects"]), "unclassified": unresolved, "files": files,
                  "layers": {layer["max_layer"]: layer["count"] for layer in census["layers"]}}
        return [TextContent(type="text", text=json.dumps(review, ensure_ascii=False)),
                Image(path=str(out / "sheet.png")).to_image_content()]


class WallPlanRow(BaseModel):
    part: str
    operation: str = Field(description="PartsList modelling operation, or omit for a deferred group")
    build_as: Literal["box", "plane", "frame", "shell", "profile_extrude", "instance"] | None = None
    library_ref: str | None = None
    representation: Literal["geometry", "inset", "texture", "not_shown"]
    reason: str


class WallPlanBody(BaseModel):
    operation: str
    input: str
    measurements: list[str]
    acceptance_material: list[str]


class WallPlanWindows(BaseModel):
    type_determination: str
    library_match: str
    generator_when: str


class WallPlanRecipe(BaseModel):
    body: WallPlanBody
    windows: WallPlanWindows | None = None
    simplification_cm: float
    simplification: str
    typical_floors: str
    expected_triangles: int
    planning_ceiling_triangles: int
    comparison: str
    rows: list[WallPlanRow]


@mcp.tool()
def model_walls(job: str, through: Literal["plan", "revise", "measure", "build"] = "build",
                recipe: WallPlanRecipe | None = None) -> list[TextContent | ImageContent]:
    """Register the current accepted parts with through=plan. With your recipe, run AGR proposal-check on the new modelling proposal and its plan sheet, returning the verified PNG. Write one row per reviewed part ID. Use the scenario and docs/procedure/oks-modelling-plan.md for proposal requirements. revise/measure/build apply to registered construction tasks."""
    folder = job_dir(job)
    with locked(folder):
        card = read(folder / "state.json")
        p = contract(job, card)
        tool_dir = str(Path(__file__).resolve().parent)
        if tool_dir not in sys.path:
            sys.path.append(tool_dir)
        construction = card.get("wall_construction")
        if through == "plan" or (not construction and not (folder / "wall-task.json").is_file()):
            if through in {"measure", "build"}:
                raise ValueError("No construction task registered for this job. For planning use through=plan.")
            if recipe is not None and through != "plan":
                raise ValueError("Submit the recipe with through=plan")
            from wall_planning import register, render
            # An accepted composition identifies source bytes and membership; a
            # new modelling proposal is evaluated under today's planning rules.
            if sha(source_file(p["source"])) != p["source_sha256"]:
                raise ValueError("The accepted floor source changed")
            planning_commit = checkout_sha()
            checked_review(folder, card)
            task = register(folder, card, p)
            result = render(folder, card, p, recipe.model_dump(exclude_none=True),
                            live=LIVE, blender=BLENDER) if recipe else task
            if checkout_sha() != planning_commit:
                raise ValueError("Planning rules changed during this request; retry")
            result["planning_commit"] = planning_commit
            result["composition_commit"] = p["commit"]
            for key in ("task_file", "image", "plan", "check", "scene"):
                if key in result:
                    result[key] = Path(result[key]).relative_to(ROOT).as_posix()
            previous = card.get("wall_planning", {})
            if recipe or any(previous.get(k) != result[k] for k in ("task_file", "planning_commit")):
                card["wall_planning"] = result
                write(folder / "state.json", card)
            reply = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
            if "image" in result:
                picture = (ROOT / result["image"]).read_bytes()
                if hashlib.sha256(picture).hexdigest() != result["picture_sha256"]:
                    raise ValueError("The displayed image differs from the checked plan")
                reply.append(Image(data=picture, format="png").to_image_content())
            return reply
        if recipe is not None:
            raise ValueError("Submit the recipe with through=plan")
        from wall_workflow import approved_plan_inputs, execute
        accepted_inputs = None
        if construction:
            task, scene, selection, names, _ = approved_plan_inputs(folder, card, p, sha)
            if construction["scope"] != task or not construction.get("message_id"):
                raise ValueError("Construction requires the operator decision on this exact wall plan")
            accepted_inputs = task, scene, selection, names
        else:
            verify_current(p)
            if p["scenario"] != "oks-vpm" or not any(part["operation"] == "contour_rebuild"
                                                      for part in p["parts_list"]["parts"]):
                raise ValueError("The proposal does not authorize a VPM wall rebuild")
        result = execute(folder, {**p, "digest": card["digest"]}, through, agr=LIVE / ".venv/Scripts/agr.exe",
                         blender=BLENDER, sha=sha, write=write, accepted_inputs=accepted_inputs)
        for k in ("working_scene", "revision", "plan", "evidence", "scene", "image", "readback"):
            if k in result:
                result[k] = Path(result[k]).relative_to(ROOT).as_posix()
        # A request to re-read an earlier checkpoint may not demote a completed one.
        order = {"working_copy_revised": 0, "measured": 1, "awaiting_wall_visual_review": 2}
        previous = card.get("wall_workflow", {})
        if order[result["status"]] >= order.get(previous.get("status"), -1):
            card["wall_workflow"] = result
            write(folder / "state.json", card)
        reply = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
        if "image" in result:
            reply.append(Image(path=str(ROOT / result["image"])).to_image_content())
        return reply


@mcp.tool()
def reveal_review(job: str) -> list[TextContent | ImageContent]:
    """Show a source/model close-up and dimensioned native vertical sections for the maximum measured sill-depth reduction. Reads the current job's built walls without editing the scenes."""
    folder = job_dir(job)
    with locked(folder):
        tool_dir = str(Path(__file__).resolve().parent)
        if tool_dir not in sys.path:
            sys.path.append(tool_dir)
        from reveal_review import review
        result = review(folder, read(folder / "state.json"))
        image_path = Path(result["image"])
        result["image"] = image_path.relative_to(ROOT).as_posix()
        return [TextContent(type="text", text=json.dumps(result, ensure_ascii=False)),
                Image(path=str(image_path)).to_image_content()]


@mcp.tool()
def window_samples(job: str) -> list[TextContent | ImageContent]:
    """Build one sample per measured window type on the accepted wall scene. For K3 use K3-floor11100-body. Returns paired source/sample PNGs and a versioned Blender scene for review."""
    folder = job_dir(job)
    if not (folder / "window-task.json").is_file():
        raise ValueError("No accepted wall version registered for window sampling")
    with locked(folder):
        card = read(folder / "state.json")
        proposal = contract(job, card)
        verify_current(proposal)
        tool_dir = str(Path(__file__).resolve().parent)
        if tool_dir not in sys.path:
            sys.path.append(tool_dir)
        from window_workflow import samples
        result = samples(folder, card, proposal, ROOT, LIVE, BLENDER, sha, write)
        card["window_workflow"] = result
        write(folder / "state.json", card)
        reply = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
        return reply + [Image(path=str(ROOT / page)).to_image_content() for page in result["review_pages"]]


@mcp.tool()
def material_ids_review(job: str) -> list[TextContent | ImageContent]:
    """Show a color-coded working material-ID proposal for a registered floor, reveals and one review window. Return the saved scene, overview and opening review with legends."""
    folder = job_dir(job)
    with locked(folder):
        card = read(folder / "state.json")
        contract(job, card)
        tool_dir = str(Path(__file__).resolve().parent)
        if tool_dir not in sys.path:
            sys.path.append(tool_dir)
        from material_ids_review import build
        result = build(folder, card, ROOT, LIVE, BLENDER, sha, write)
        card["material_ids_review"] = result
        write(folder / "state.json", card)
        reply = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
        return reply + [Image(path=str(ROOT / page)).to_image_content() for page in result["review_pages"]]


@mcp.tool()
def brick_material_sample(job: str) -> list[TextContent | ImageContent]:
    """Apply the operator-selected 280 × 85 mm brick-look tile on a copy of the registered wall patch. Return paired before/after review and native evidence."""
    folder = job_dir(job)
    with locked(folder):
        card = read(folder / "state.json")
        contract(job, card)
        tool_dir = str(Path(__file__).resolve().parent)
        if tool_dir not in sys.path:
            sys.path.append(tool_dir)
        from brick_sample import build
        result = build(folder, card, ROOT, K3.parents[1], BLENDER, sha, write)
        card["brick_sample"] = result
        write(folder / "state.json", card)
        reply = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
        return reply + [Image(path=str(ROOT / result["review"])).to_image_content()]


@mcp.tool()
def build_accepted_decor(job: str) -> list[TextContent | ImageContent]:
    """Assemble the approved decor subset on a new copy of the accepted floor; show overview and source comparison for visual review."""
    folder = job_dir(job)
    with locked(folder):
        card = read(folder / "state.json")
        proposal = contract(job, card)
        tool_dir = str(Path(__file__).resolve().parent)
        if tool_dir not in sys.path:
            sys.path.append(tool_dir)
        from decor_build import build
        result = build(folder, card, proposal, ROOT, BLENDER, sha, write)
        card["decor_workflow"] = result
        write(folder / "state.json", card)
        reply = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
        return reply + [Image(path=str(ROOT / page)).to_image_content() for page in result["review_pages"]]


@mcp.tool()
def measure_decor_projection(job: str) -> list[TextContent | ImageContent]:
    """Measure the reviewed facade strips relative to adjacent cladding. Show dimensioned section PNGs; leave geometry untouched."""
    folder = job_dir(job)
    with locked(folder):
        card = read(folder / "state.json")
        contract(job, card)
        tool_dir = str(Path(__file__).resolve().parent)
        if tool_dir not in sys.path:
            sys.path.append(tool_dir)
        from decor_projection import measure
        result = measure(folder, card, ROOT, LIVE, BLENDER, sha)
        reply = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
        return reply + [Image(path=str(ROOT / page)).to_image_content() for page in result["review_pages"]]


@mcp.tool()
def revise_window_sample(job: str, sample: str, remark: str) -> list[TextContent | ImageContent]:
    """Revise the lower junction of one pending window prototype from its source section. Return comparison PNGs."""
    folder = job_dir(job)
    if not (folder / "window-task.json").is_file():
        raise ValueError("No window review job registered")
    with locked(folder):
        card = read(folder / "state.json")
        proposal = contract(job, card)
        # A revision consumes the registered, hash-checked sample version.
        # Revalidate the source and the two modeling rules across checkout updates.
        if sha(source_file(proposal["source"])) != proposal["source_sha256"]:
            raise ValueError("The source of the registered sample changed")
        binding = read(folder / "window-task.json")
        if binding.get("route_commit") != proposal["commit"]:
            raise ValueError("Window route has not been verified for this proposal")
        for route in ("docs/scenarios/oks-vpm.md", "docs/procedure/node-r4-window-glazing.md"):
            if sha(LIVE / route) != binding.get("route_hashes", {}).get(route):
                raise ValueError(f"The approved window route changed: {route}")
        tool_dir = str(Path(__file__).resolve().parent)
        if tool_dir not in sys.path:
            sys.path.append(tool_dir)
        from window_workflow import revise_sample
        result = revise_sample(folder, card, sample, remark, ROOT, BLENDER, sha)
        card["window_revision"] = result
        write(folder / "state.json", card)
        reply = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
        return reply + [Image(path=str(ROOT / page)).to_image_content() for page in result["review_pages"]]


@mcp.tool()
def registry(scenario: str = "") -> dict:
    """Read the live scenario catalogue or return the selected card and required reads, including limitations."""
    table = read(LIVE / "docs/scenarios/scenarios.json")
    cells = table["cells"]
    if scenario:
        cells = [c for c in cells if c["id"] == scenario]
        if not cells:
            raise ValueError("Unknown scenario; list registry first")
    result = {"commit": checkout_sha(), "profiles": list(table["profiles"]), "objects": list(table["objects"]),
              "cells": cells}
    if scenario == "oks-vpm":
        result["modelling_references"] = [
            "docs/procedure/oks-modelling-plan.md", "docs/domain/areas/body.md",
            "docs/domain/areas/windows.md", "docs/procedure/node-r4-window-glazing.md",
            "docs/research/body-modelling.md", "schemas/BodyPlan.schema.json",
            "library/windows/README.md",
        ]
    return result


@mcp.tool()
def reference(path: str, offset: int = 0) -> dict:
    """Read a page of a project rule or schema by its path in the read-only canonical clone."""
    p = (LIVE / path).resolve(strict=True)
    rel = p.relative_to(LIVE.resolve())
    task_reference = rel.parent.as_posix() == "jobs/4bk-k3" and rel.name in {
        "TASK.md", "STATE.md", "PASSPORT.md", "passport.json", "sources.json", "SOURCE_ANALYSIS.md"}
    if not task_reference and rel.parts[0] not in {"docs", "schemas", "routes", "standards", "library", "technical_library", ".agents"} and rel.as_posix() not in {"AGENTS.md", "GLOSSARY.md", "README.md"}:
        raise ValueError("Choose a reference in the project's documentation, skills, library or schemas")
    if p.suffix.lower() not in {".md", ".json", ".yaml", ".yml"} or not p.is_file() or offset < 0:
        raise ValueError("Choose a text reference and a nonnegative offset")
    with p.open(encoding="utf-8-sig") as handle:
        if offset:
            handle.read(offset)
        chunk = handle.read(16001)
    return {"path": rel.as_posix(), "text": chunk[:16000],
            "next_offset": offset + 16000 if len(chunk) > 16000 else None}


@mcp.tool()
def k3_source_documents(previews: list[str] | None = None) -> list[TextContent | ImageContent]:
    """List K3 source drawing/model filenames and architect images. Pass up to four listed image paths per call to view. CAD/BIM entries are filenames only."""
    from PIL import Image as Raster

    inbox = K3.parents[1].resolve(strict=True)
    architect = inbox / "ТЗ_Архитекторы"
    if previews:
        if len(previews) > 4:
            raise ValueError("Choose up to four architect images at a time")
        result = []
        for name in previews:
            path = (inbox / name).resolve(strict=True)
            if path.parent != architect or path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
                raise ValueError("Choose a listed architect image")
            with Raster.open(path) as source:
                width, height = source.size
                source.draft("RGB", (1400, 1400))
                source.thumbnail((1400, 1400))
                stream = io.BytesIO()
                source.convert("RGB").save(stream, format="JPEG", quality=85)
            result.append(TextContent(type="text", text=f"{path.name} — {width} × {height}"))
            result.append(Image(data=stream.getvalue(), format="jpeg").to_image_content())
        return result

    entries = []
    for directory, dirs, files in os.walk(inbox, followlinks=False):
        root = Path(directory)
        dirs[:] = [name for name in dirs if not (root / name).is_symlink() and not (root / name).is_junction()]
        for name in files:
            path = root / name
            suffix = path.suffix.lower()
            raster = root == architect and suffix in {".png", ".jpg", ".jpeg"}
            if (raster or suffix in {".pdf", ".dwg", ".dxf", ".rvt", ".dwf", ".dwfx"}) and not path.is_symlink():
                entries.append({"path": path.relative_to(inbox).as_posix(), "image_preview": raster})
    return [TextContent(type="text", text=json.dumps(sorted(entries, key=lambda e: e["path"]), ensure_ascii=False))]


INDEX_ROW_LIMIT = 100_000
INDEX_TIMEOUT_S = 30
INDEX_FORMAT = "fbx_source_mesh_index/1"
INSTANCE_SUFFIX = re.compile(r"\s*\[\d+\](?:_\[\d+\])*(?:\.\d+)?$")
FBX_ID = re.compile(r"-?[1-9][0-9]{0,18}")


def index_rows(report, path, fingerprint):
    if (report["format"] != INDEX_FORMAT or report["geometry_payloads_validated"] is not False
            or type(report["fbx_version"]) is not int or report["fbx_version"] < 7400
            or not re.fullmatch(r"\d+\.\d+\.\d+", report["python"])):
        raise ValueError("Unsupported source index version or evidence scope")
    source = report["source"]
    if (source["sha256"] != fingerprint or Path(source["path"]) != path
            or type(source["bytes"]) is not int or source["bytes"] != path.stat().st_size):
        raise ValueError("Source index identity does not match the inspected FBX")
    coverage = report["coverage"]
    rows = report["objects"]
    fields = ("limit", "total", "returned", "omitted_by_limit", "non_mesh_models")
    if (coverage["scope"] != "binary_fbx_mesh_model_records" or coverage["order"] != "name_then_model_id"
            or any(type(coverage[key]) is not int or coverage[key] < 0 for key in fields)
            or not isinstance(rows, list) or not rows or coverage["limit"] != INDEX_ROW_LIMIT
            or len(rows) != coverage["returned"] or len(rows) != min(coverage["total"], INDEX_ROW_LIMIT)
            or coverage["omitted_by_limit"] != coverage["total"] - len(rows)
            or coverage["complete"] is not (coverage["omitted_by_limit"] == 0)):
        raise ValueError("Source index coverage is inconsistent or empty")
    seen = set()
    for row in rows:
        key = row["model_id"]
        if (not isinstance(row["name"], str) or not row["name"] or row["fbx_type"] != "Mesh"
                or not FBX_ID.fullmatch(key) or key in seen):
            raise ValueError(f"Invalid or duplicated source index row: {key!r}")
        parent = row["parent"]
        if (not FBX_ID.fullmatch(row["geometry_id"])
                or (parent is not None and (not FBX_ID.fullmatch(parent["model_id"])
                                            or not isinstance(parent["name"], str) or not parent["name"]))
                or any(type(row[field]) is not int or row[field] < 0 for field in
                       ("declared_vertex_count", "declared_polygon_index_count"))):
            raise ValueError(f"Invalid source index links or declarations: {key!r}")
        seen.add(key)
    return rows


def compact_label(label):
    # Cap JSON-escaped UTF-8 bytes (not just characters), including control characters.
    prefix = label[:160]
    while len(json.dumps(prefix, ensure_ascii=False).encode("utf-8")) > 160:
        prefix = prefix[:-1]
    return prefix + ("…" if len(prefix) < len(label) else "")


def inspect_source_index(path, name_contains, offset, limit):
    fingerprint = sha(path)
    revision = checkout_sha()
    cache = ROOT / ".agr-cache"
    cache.mkdir(exist_ok=True)
    if cache.resolve() != cache:
        raise ValueError("Source index output directory must not be redirected")
    # Unique, never reused: no stale success after a failed subprocess, nor shared .partial file.
    run = Path(tempfile.mkdtemp(prefix="source-index-", dir=cache))
    target = run / "index.json"
    try:
        command = [sys.executable, "-B", "-I", str(LIVE / "tools/blender/fbx_structure.py"),
                   str(path), str(target), "--inventory-limit", str(INDEX_ROW_LIMIT)]
        result = subprocess.run(command, cwd=run, stdin=subprocess.DEVNULL, capture_output=True,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=INDEX_TIMEOUT_S)
        if result.returncode or not target.is_file():
            diagnostic = (result.stdout + result.stderr).decode("utf-8", "replace")[-800:].strip()
            raise ValueError(f"shared CLI returned {result.returncode} without a usable receipt: {diagnostic}")
        report = read(target)
        rows = index_rows(report, path, fingerprint)
        if sha(path) != fingerprint or checkout_sha() != revision:
            raise ValueError("Input or shared reader checkout changed during inspection")
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"FBX source index exceeded {INDEX_TIMEOUT_S} s; Blender was not started") from exc
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"FBX source index failed: {str(exc)[:900]}") from exc

    query = name_contains.casefold()
    matched = [row for row in rows if query in row["name"].casefold()]
    counts = Counter(INSTANCE_SUFFIX.sub("", row["name"]).strip() or row["name"] for row in rows)
    top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:18]
    # An unfiltered initial call is an overview, not the first alphabetic page.
    page = matched[offset:offset + min(limit, 12)] if query or offset else []
    next_offset = offset + len(page)
    return {"source": str(path), "sha256": fingerprint, "format": report["format"],
            "fbx_version": report["fbx_version"], "python": report["python"], "reader_commit": revision,
            "coverage": {key: report["coverage"][key] for key in
                         ("scope", "order", "limit", "total", "returned", "omitted_by_limit", "non_mesh_models", "complete")},
            "fbx_type_counts": dict(Counter(row["fbx_type"] for row in rows)),
            "name_groups": {"scope": "all indexed rows; raw name labels with trailing instance IDs removed; not Revit family IDs",
                            "distinct": len(counts), "top": [{"label": compact_label(label), "count": count} for label, count in top],
                            "other_rows": len(rows) - sum(count for _, count in top)},
            "match_count": len(matched), "match_count_exact": report["coverage"]["complete"],
            "sample_offset": offset, "sample_next_offset": next_offset if page and next_offset < len(matched) else None,
            "sample": [{"model_id": row["model_id"], "name": compact_label(row["name"])} for row in page],
            "index_file": str(target), "geometry_payloads_validated": False, "step0_accepted": False,
            "measurement": "Names and links only: no world elevations, contours or Step 0 approval. Use "
                           "name_contains for index lookup. inspect_fbx(mode=\"geometry\") and elevation_bands "
                           "explicitly use the full read-only Blender route (840 s; may fail on dense input). "
                           "Use read-only Revit intake if a registered RVT/IFC is available."}


def facts_for(path):
    fingerprint = sha(path)
    cache = ROOT / ".agr-cache" / fingerprint / checkout_sha()
    factfile = cache / "structure.json"
    if not factfile.is_file():
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            target = Path(tmp) / "structure.json"
            blender(LIVE / "tools/blender/fbx_structure.py", [path, target], tmp, timeout=840)
            facts = read(target)
            if facts["source"]["sha256"] != fingerprint or sha(path) != fingerprint:
                raise ValueError("Input changed during FBX inspection")
            os.replace(target, factfile)
    return read(factfile)


@mcp.tool()
def inspect_fbx(source: str, name_contains: str = "", z_min: float | None = None,
                z_max: float | None = None, offset: int = 0, limit: int = 15,
                mode: Literal["index", "geometry"] = "index") -> dict:
    """Read-only FBX. Default: source mesh name/link index, aggregate labels and JSON path; name query pages up to 12.

    No measured geometry or Step 0 approval in index mode. Explicit geometry mode imports in Blender for
    measured bounds, triangles, materials and optional Z filtering; it may time out on dense sources.
    """
    if (offset < 0 or not 1 <= limit <= 80
            or any(z is not None and not math.isfinite(z) for z in (z_min, z_max))
            or (z_min is not None and z_max is not None and z_min >= z_max)):
        raise ValueError("Invalid page or Z interval")
    if mode == "index":
        if z_min is not None or z_max is not None:
            raise ValueError('Z needs mode="geometry"; the source index has no measured elevations')
        return inspect_source_index(source_file(source), name_contains, offset, limit)
    path = source_file(source)
    facts = facts_for(path)
    meshes = [r for r in facts["objects"] if r.get("triangles", 0)]
    matched = [r for r in meshes if name_contains.casefold() in r["name"].casefold()
               and (z_min is None or r["bbox"]["max"][2] > z_min)
               and (z_max is None or r["bbox"]["min"][2] < z_max)]
    return {"source": str(path), "sha256": facts["source"]["sha256"], "units": facts["units"],
            "objects": len(facts["objects"]), "mesh_count": len(meshes),
            "triangles": sum(r["triangles"] for r in meshes),
            "bounds_m": [[func(r["bbox"][key][i] for r in meshes) for i in range(3)]
                         for func, key in [(min, "min"), (max, "max")]],
            "match_count": len(matched), "sample_offset": offset,
            "sample": [{k: r[k] for k in ("name", "triangles", "bbox", "material_slots")}
                       for r in matched[offset:offset + limit]]}


@mcp.tool()
def elevation_bands(source: str, name_contains: str) -> dict:
    """Count matching source meshes by their measured minimum and maximum Z (metres, rounded to 1 mm). Use adjacent matching bands for evidence of repetition. Tall objects can span multiple storeys."""
    facts = facts_for(source_file(source))
    bands = {}
    for obj in facts["objects"]:
        if not obj.get("triangles") or name_contains.casefold() not in obj["name"].casefold():
            continue
        bounds = obj["bbox"]
        key = (round(bounds["min"][2], 3), round(bounds["max"][2], 3))
        bands[key] = bands.get(key, 0) + 1
    strongest = sorted(bands, key=lambda key: (-bands[key], key))[:120]
    return {"name_contains": name_contains, "distinct_bands": len(bands), "mesh_count": sum(bands.values()),
            "bands": [{"min_m": a, "max_m": b, "count": bands[(a, b)]} for a, b in sorted(strongest)]}


@mcp.tool()
def measure_fbx_selected(source: str, index_file: str, model_ids: list[str]) -> dict:
    """Measure 1–31 explicit Model ID strings from inspect_fbx(mode="index") on the same local FBX copy.

    Pass its index_file unchanged; search/page the index to find the IDs, not names or Geometry IDs.
    Uses the shared binary FBX CLI without Blender. Returns per-ID bounds and a JSON receipt with
    vertices and polygons in FBX world XYZ metres (file axes, not project datum). Incomplete selections
    are errors. This is not a floor schedule, a typical-floor contour, or Step 0 approval.
    """
    from math import isfinite

    if not 1 <= len(model_ids) <= 31 or any(not re.fullmatch(r"-?[1-9][0-9]{0,18}", key) for key in model_ids):
        raise ValueError("Select 1–31 explicit canonical Model ID strings")
    if len(set(model_ids)) != len(model_ids):
        raise ValueError("Duplicate Model ID in selection")
    path = source_file(source)
    inputs = ROOT / "inputs"
    if inputs.resolve() != inputs or not path.is_relative_to(inputs):
        raise ValueError("Selected geometry requires the FBX copy under the project's inputs directory")
    cache = ROOT / ".agr-cache"
    index = ROOT / index_file
    resolved = index.resolve(strict=True)
    if (resolved != index or resolved.parent.parent != cache or resolved.name != "index.json"
            or not resolved.parent.name.startswith("source-index-") or not resolved.is_file()):
        raise ValueError("Use index_file from inspect_fbx(mode='index') in this project's cache")
    root = Path(os.environ.get("AGR_FBX_MEASURE_PILOT_ROOT", str(LIVE))).resolve(strict=True)
    cli = root / "tools/blender/fbx_structure.py"
    if not (cli.is_file() and cli.with_name("fbx_selected_geometry.py").is_file()):
        raise ValueError("The configured AGR pilot checkout does not contain the selected FBX reader (pilot PR #2320)")
    revision = checkout_sha(root)
    # Never accept output paths from the caller or reuse old receipts and their .partial names.
    run = Path(tempfile.mkdtemp(prefix="source-measure-", dir=cache))
    output = run / "geometry.json"
    timeout = 30
    command = [sys.executable, "-B", "-I", str(cli), str(path), str(output), "--measure-index", str(resolved),
               *(f"--model-id={key}" for key in model_ids)]
    try:
        result = subprocess.run(command, cwd=run, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"Selected FBX measurement exceeded {timeout} s; Blender was not started") from exc
    if result.returncode not in (0, 2) or not output.is_file():
        diagnostic = (result.stderr or result.stdout).decode("utf-8", "replace").strip()[-900:]
        raise ValueError(f"Shared FBX measurement failed (exit {result.returncode}): {diagnostic}")
    if output.resolve() != output or output.samefile(path) or output.samefile(resolved):
        raise ValueError("Selected FBX measurement output aliases an input or is redirected")
    raw = output.read_bytes()
    report = json.loads(raw)
    rows = report["objects"]
    scope = report["coverage"]
    frame = report["frame"]
    if (report["format"] != "fbx_selected_geometry/1" or [row["model_id"] for row in rows] != model_ids
            or scope["selected"] != len(model_ids) or checkout_sha(root) != revision
            or (frame["space"], frame["coordinate_order"], frame["coordinate_unit"]) != ("fbx_world", "file_xyz", "m")
            or Path(report["source"]["path"]) != path or report["source"]["sha256"] != sha(path)
            or Path(report["index"]["path"]) != resolved or report["index"]["sha256"] != sha(resolved)):
        raise ValueError("Selected FBX receipt does not match requested IDs, input bytes or reader revision")
    if (result.returncode or report["status"] != "measured" or scope["measured"] != len(model_ids)
            or any(row["status"] != "measured" for row in rows)):
        omitted = "; ".join(f"{row['model_id']}: {row['reason'][:160]}" for row in rows if row["status"] == "omitted")
        raise ValueError(f"Selected FBX measurement incomplete (exit {result.returncode}, {report['status']}, "
                         f"{scope['measured']}/{scope['selected']} measured): {omitted}")
    objects = []
    for row in rows:
        vertices = row["vertices_m"]
        axes = list(zip(*vertices, strict=True))
        if len(axes) != 3 or not all(isfinite(v) for axis in axes for v in axis) or not row["polygons"]:
            raise ValueError(f"Missing or non-finite measured geometry for Model ID {row['model_id']}")
        objects.append({"model_id": row["model_id"], "geometry_id": row["geometry_id"],
                        "parent_model_id": row["parent"]["model_id"] if row["parent"] is not None else None,
                        "vertices": len(vertices), "polygons": len(row["polygons"]),
                        "bounds_m": {"min": [min(axis) for axis in axes], "max": [max(axis) for axis in axes]}})
    return {"format": report["format"], "status": report["status"], "source": report["source"],
            "index": report["index"], "frame": frame, "coverage": scope, "objects": objects,
            "measurement_file": str(output), "measurement_sha256": hashlib.sha256(raw).hexdigest(),
            "reader_commit": revision, "step0_accepted": False}


SHEET_INPUT = "stage-sheet-input.json"
SHEET_DUMP = "stage-sheet-dump.json"
SHEET_CONFIG = "stage-sheet.json"


def _pin_sheet_file(stack, path):
    # The subprocess reads the same ordinary files. Deny writes and replacement until it exits.
    if not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1:
        raise ValueError(f"Stage-sheet input {path.name} is missing or linked; stage an ordinary verified copy")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING
    handle = create(str(path), 0x80000000, 1, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ValueError(f"Cannot pin {path.name}; close its writer and retry") from ctypes.WinError(ctypes.get_last_error())
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    stack.callback(kernel.CloseHandle, handle)
    if path.resolve(strict=True) != path or path.stat().st_nlink != 1:
        raise ValueError(f"Stage-sheet input {path.name} changed or is linked; restage the verified copy")


def _stage_sheet_input(stack, folder, source):
    """Read the operator-staged envelope, not claims or a receipt path supplied by the model."""
    from dt_ai.core.io import read_json

    try:
        copy = source_file(source)
    except OSError as exc:
        raise ValueError("FBX copy not available; stage an existing FBX in this project's inputs folder") from exc
    inputs = ROOT / "inputs"
    if inputs.resolve() != inputs or not copy.is_relative_to(inputs) or ROOT / source != copy:
        raise ValueError("Stage-sheet bootstrap requires an ordinary FBX copy in this project's inputs folder")
    receipt, dump = folder / SHEET_INPUT, folder / SHEET_DUMP
    for path in (receipt, dump, copy):
        _pin_sheet_file(stack, path)
    raw = receipt.read_bytes()
    try:
        scope = read_json(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid trusted stage-sheet input: {exc}; ask the intake owner to restage it") from exc

    expected = {"schema", "source_sha256", "dump_sha256", "section", "floor_z_m", "coverage", "scope_evidence"}
    if not isinstance(scope, dict) or not scope:
        raise ValueError("Missing trusted stage-sheet input; ask the intake owner for a verified scope receipt")
    if scope.keys() != expected:
        raise ValueError(f"Missing or unknown trusted stage-sheet input fields: {sorted(expected ^ scope.keys())}; restage the receipt")
    if scope["schema"] != "opencode-stage-sheet-input/1":
        raise ValueError("Unsupported stage-sheet input schema; use a trusted full dump or wait for Pilot #2339")
    for key in ("section", "scope_evidence"):
        if not isinstance(scope[key], str) or not scope[key].strip():
            raise ValueError(f"Unverified {key}; obtain explicit section and datum evidence from the intake owner")
    if scope["coverage"] != "complete-section-at-floor-z":
        raise ValueError("Unconfirmed coverage; have the intake owner verify the entire section at the stated floor Z")
    z = scope["floor_z_m"]
    if (not isinstance(z, list) or len(z) != 2
            or any(type(v) not in (int, float) or not -sys.float_info.max <= v <= sys.float_info.max for v in z)
            or z[0] >= z[1]):
        raise ValueError("Invalid floor_z_m; obtain two finite and strictly ordered world-Z marks in metres")
    for role, path in (("source", copy), ("dump", dump)):
        if scope[f"{role}_sha256"] != sha(path):
            raise ValueError(f"Stage-sheet {role} SHA-256 mismatch; restage the intake receipt for these exact bytes")
    # The OpenCode stdio launcher need not inherit WINDIR (Pillow's font search).
    font = Path(os.environ["SystemRoot"]) / "Fonts" / "arial.ttf"
    if not font.is_file():
        raise ValueError("Arial with Cyrillic is unavailable; ask the workstation operator to restore the system font")
    config = {"source": str(copy), "dump": dump.name, "floor_z_m": z, "font": str(font)}
    data = json.dumps(config, ensure_ascii=False, indent=2, allow_nan=False).encode()
    return config, data, scope, hashlib.sha256(raw).hexdigest()


def _prepare_stage_sheet(folder, source):
    from dt_ai.intake import stage_sheet as owner

    target = folder / SHEET_CONFIG
    if os.path.lexists(target):
        raise ValueError("Bootstrap will not replace stage-sheet.json; keep the prior job or stage a new version")
    with ExitStack() as stack:
        config, raw, scope, input_sha = _stage_sheet_input(stack, folder, source)
        # Reuse the shared Step 0 preflight with the dump explicitly present (no Blender path).
        paths = {"source": Path(config["source"]), "dump": folder / SHEET_DUMP, "rules": owner.sp.DEFAULT_RULES}
        try:
            owner._census(owner.Config.model_validate(config), paths, {"source": scope["source_sha256"]}, folder, None)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Shared stage-sheet rejected the trusted dump; ask the intake owner to replace it: {exc}") from exc
        with tempfile.TemporaryDirectory(prefix=".stage-bootstrap-", dir=folder) as scratch:
            pending = Path(scratch) / SHEET_CONFIG
            with pending.open("xb") as handle:
                handle.write(raw)
            try:
                os.rename(pending, target)  # Windows rename cannot overwrite a concurrent writer.
            except FileExistsError as exc:
                raise ValueError("Bootstrap will not replace stage-sheet.json; use a new job version") from exc
    return {"status": "prepared", "config": str(target), "config_sha256": hashlib.sha256(raw).hexdigest(),
            "input_sha256": input_sha, "scope": scope, "step0_accepted": False}


def _uses_sheet_bootstrap(folder):
    from dt_ai.core.io import read_json

    if any(os.path.lexists(folder / name) for name in (SHEET_INPUT, SHEET_DUMP)):
        return True
    try:
        config = read_json((folder / SHEET_CONFIG).read_bytes())
    except (FileNotFoundError, ValueError):
        return False  # Let the original CLI diagnose missing/malformed manual config.
    return isinstance(config, dict) and config.get("dump") == SHEET_DUMP


@mcp.tool(structured_output=False)
def stage_sheet(job: str, stage: Literal["0", "3", "readback"],
                plan_only: bool = False, prepare_source: str | None = None) -> list[TextContent | ImageContent]:
    """Show the shared AGR stage sheet inline; never records approval.

    For a new Step 0 job, use stage="0" and prepare_source with the authorized local FBX copy.
    The intake owner must stage verified input and dump files in the job first. Bootstrap only
    writes the new config and returns text, not a picture or a decision. Call again without
    prepare_source and with plan_only=true to show its scoped plan without a full import.
    Existing manually prepared configs still go to the shared CLI unchanged. Attach only this one sheet in
    the turn. Ask about the returned stage and reply options in this session and put
    AGR_STAGE_SHEET_SHA256: <returned sha256> on its own plain-text line in the question.
    Do not substitute parts_preview or ask for a decision if the picture was not shown.
    """
    folder = job_dir(job)
    store = folder / "stage-sheets"
    if folder != JOBS / job or store.resolve() != store:
        raise ValueError("Stage sheet job and output store must not be redirected")
    if prepare_source is not None:
        if stage != "0" or plan_only:
            raise ValueError('Bootstrap only prepares Step 0; use stage="0", prepare_source, and omit plan_only')
        data = _prepare_stage_sheet(folder, prepare_source)
        return [TextContent(type="text", text=json.dumps(data, ensure_ascii=False))]

    with ExitStack() as stack:
        bound = None
        if _uses_sheet_bootstrap(folder):
            from dt_ai.core.io import read_json

            if not plan_only or stage == "readback":
                raise ValueError('For bootstrapped jobs use stage="0" or "3" with plan_only=true; no full import')
            target = folder / SHEET_CONFIG
            _pin_sheet_file(stack, target)
            current = target.read_bytes()
            stored = read_json(current)
            if not isinstance(stored, dict) or not isinstance(stored.get("source"), str):
                raise ValueError("Invalid bootstrapped config; stage a new verified job")
            _, raw, scope, _ = _stage_sheet_input(stack, folder, stored["source"])
            if current != raw:
                raise ValueError("Bootstrapped config does not match the trusted input; stage a new job version")
            bound = {"source": scope["source_sha256"], "dump": scope["dump_sha256"],
                     "config": hashlib.sha256(raw).hexdigest()}
        return _render_stage_sheet(folder, store, stage, plan_only, bound)


def _render_stage_sheet(folder, store, stage, plan_only, bound):
    from dt_ai.intake.stage_sheet import validate_sheet

    output = store / uuid.uuid4().hex
    command = [sys.executable, "-B", "-I", "-X", "utf8", "-m", "dt_ai.cli.agr",
               "stage-sheet", str(folder), stage, "--out", str(output)]
    if plan_only:
        command.append("--plan-only")
    try:
        result = subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=840)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Shared agr stage-sheet exceeded 840 s; no sheet returned") from exc
    if result.returncode:
        diagnostic = (result.stderr or result.stdout).decode("utf-8", "replace").strip()[-3200:]
        raise ValueError(f"Shared agr stage-sheet failed (exit {result.returncode}): {diagnostic}")

    reported = json.loads(result.stdout)
    receipt = output / "stage-sheet.receipt.json"
    png = output / "stage-sheet.png"
    if (reported["requested_stage"] != stage or Path(reported["receipt"]) != receipt
            or Path(reported["png"]) != png or receipt.resolve(strict=True) != receipt
            or png.resolve(strict=True) != png):
        raise ValueError("Shared agr stage-sheet did not return this call's evidence")
    data = validate_sheet(folder, reported["stage"], reported["sha256"], receipt=receipt)
    raw = png.read_bytes()
    if (data != reported or hashlib.sha256(raw).hexdigest() != data["sha256"]
            or (bound and any(data["inputs"].get(role) != digest for role, digest in bound.items()))):
        raise ValueError("Stage sheet changed before attachment; show a new sheet")
    return [TextContent(type="text", text=json.dumps(data, ensure_ascii=False)),
            ImageContent(type="image", mimeType="image/png", data=base64.b64encode(raw).decode("ascii"))]


def record_stage_reply(job, stage, sheet_hash, receipt, session_id, quote):
    """Operator-only: verify live OpenCode provenance, then use the shared decision writer."""
    from dt_ai.intake.stage_sheet import stage_decision, validate_sheet

    tool_dir = str(Path(__file__).resolve().parent)
    if tool_dir not in sys.path:
        sys.path.append(tool_dir)
    from opencode_decision import verify_stage_reply

    folder = job_dir(job)
    store = folder / "stage-sheets"
    receipt = Path(os.path.abspath(receipt))
    if (folder != JOBS / job or receipt.parent.parent != store
            or not re.fullmatch(r"[0-9a-f]{32}", receipt.parent.name)
            or receipt.name != "stage-sheet.receipt.json" or receipt.resolve(strict=True) != receipt):
        raise ValueError("Use the original stage sheet receipt in this job's MCP output directory")
    data = validate_sheet(folder, stage, sheet_hash, receipt=receipt)
    try:
        text = verify_stage_reply(session_id, quote, data, job, ROOT)
    except (KeyError, TypeError) as exc:
        raise ValueError("Unexpected OpenCode session export format; no decision recorded") from exc
    return stage_decision(folder, stage, sheet_hash, text, who=os.getlogin(), session=session_id,
                          source="opencode", receipt=receipt)


@mcp.tool()
def propose(job: str, source: str, scenario: str, pilot: str, parts_list: dict, export_fbx: bool = False) -> dict:
    """Save the proposed bounded pilot and a complete AGR PartsList. Inspect the FBX and agree the product first. Read schemas/PartsList.schema.json as needed. Set export_fbx only for an explicitly requested pilot FBX; it is included in the approved scope. Does not authorize production."""
    cell = registry(scenario)["cells"][0]
    if cell["status"] != "ready" or scenario == "maf-npm-to-vpm":
        raise ValueError("Frozen or plan-only scenario; consult the live card before proceeding")
    if not pilot.strip():
        raise ValueError("Describe the first piece and its evidence")
    path = source_file(source)
    fingerprint = sha(path)
    parts = PartsList.model_validate(parts_list)
    if parts.status != "draft" or parts.gate1:
        raise ValueError("Submit an unapproved draft")
    if not any(s.kind in ("model", "synthetic") and s.sha256 == fingerprint for s in parts.sources):
        raise ValueError("Include the measured FBX SHA256 in the PartsList sources")
    if parts.synthetic != (path == FIXTURE.resolve()) and (path == K3.resolve() or path == FIXTURE.resolve()):
        raise ValueError("Source fixture status mismatch")
    draft = {"job": job, "source": str(path), "source_sha256": fingerprint, "scenario": scenario,
             "commit": checkout_sha(), "pilot": pilot, "export_fbx": export_fbx,
             "parts_list": parts.model_dump(mode="json", exclude_none=True)}
    identity = digest(draft)
    folder = job_dir(job)
    with locked(folder):
        card = folder / "state.json"
        previous = read(card) if card.exists() else {}
        if previous.get("digest") == identity:
            return state(job)
        if any(key in previous for key in ("wall_workflow", "window_workflow")):
            raise ValueError("This job contains a modeling version. Continue its review or propose a separate job.")
        write(folder / "proposals" / (identity + ".json"), draft)
        next_state = {k: previous[k] for k in ("composition_history", "deferred_meshes") if k in previous}
        if "composition_decision" in previous:
            next_state.setdefault("composition_history", []).append(previous["composition_decision"])
        write(card, {**next_state, "digest": identity, "stage": "awaiting_gate1", "changed": now()})
    return state(job)


def contract(job, data):
    folder = job_dir(job)
    proposal = read(folder / "proposals" / (data["digest"] + ".json"))
    if digest(proposal) != data["digest"] or proposal["job"] != job:
        raise ValueError("Proposal integrity check failed")
    return proposal


def verify_current(proposal):
    if sha(source_file(proposal["source"])) != proposal["source_sha256"]:
        raise ValueError("The approved input changed; inspect it and submit a new proposal")
    if proposal["commit"] != checkout_sha():
        raise ValueError("The canonical revision changed; review the current route and submit a fresh proposal")


@mcp.tool()
def state(job: str) -> dict:
    """Read the job's current stage, exact pilot, proposed parts, human decision and latest evidence."""
    file = job_dir(job) / "state.json"
    if not file.exists():
        return {"job": job, "stage": "intake"}
    data = read(file)
    plan = contract(job, data)
    return {**data, "job": job, "scenario": plan["scenario"], "source_sha256": plan["source_sha256"],
            "pilot": plan["pilot"], "export_fbx": plan.get("export_fbx", False),
            "parts": [r["id"] for r in plan["parts_list"]["parts"]],
            "proposal_file": str(file.parent / "proposals" / (data["digest"] + ".json"))}


def checked_review(folder, data):
    record = data.get("parts_review", {})
    key = record.get("selection_digest", "")
    if record.get("proposal_digest") != data["digest"] or not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Show the exact proposal with parts_preview before confirming Gate 1")
    path = folder / "proposals" / data["digest"] / key / "parts.png"
    selection = read(path.with_name("selection.json"))
    if digest(selection) != key or selection["digest"] != data["digest"] or sha(path) != record["image_sha256"]:
        raise ValueError("The visual evidence changed; submit a new review")
    return path


@mcp.tool()
def parts_preview(job: str, proposal_digest: str, groups: list[dict] | None = None) -> Image:
    """Show a pre-build, source-geometry parts sheet for this exact proposal. Provide one group per PartsList ID: {part, names: [exact FBX mesh names], note: short description, excluded: optional boolean}. For unlocated or excluded parts use names: [] and give a reason. Mark explicitly omitted parts excluded: true. Repeat without groups to reopen the current PNG. Link the path in state.parts_review.image in your user-facing reply before requesting approval."""
    folder = job_dir(job)
    if groups is None:
        data = read(folder / "state.json")
        if data["digest"] != proposal_digest:
            raise ValueError("Stale proposal")
        return Image(path=str(checked_review(folder, data)))
    with locked(folder):
        data = read(folder / "state.json")
        if data["digest"] != proposal_digest:
            raise ValueError("Stale proposal")
        if data["stage"] not in {"awaiting_gate1", "parts_accepted", "approved_pilot"}:
            raise ValueError("Create a new proposal before changing an already built or declined pilot")
        plan = contract(job, data)
        verify_current(plan)
        expected = [p["id"] for p in plan["parts_list"]["parts"]]
        if len(groups) != len(expected) or {g["part"] for g in groups} != set(expected):
            raise ValueError("Supply one group per proposed part")
        ordered = []
        selected = set()
        for part in expected:
            group = next(g for g in groups if g["part"] == part)
            names, note = group.get("names"), group.get("note", "")
            if not isinstance(names, list) or any(not isinstance(n, str) or not n for n in names):
                raise ValueError("Use exact source object names")
            if len(names) != len(set(names)) or selected.intersection(names):
                raise ValueError("Map each source mesh once; explain shared mesh components in the legend")
            if not isinstance(note, str) or len(note) > 250 or (not names and not note.strip()):
                raise ValueError("Give a short reason for every unlocated part (250 characters maximum)")
            excluded = group.get("excluded", False)
            if not isinstance(excluded, bool) or (excluded and names):
                raise ValueError("An excluded part cannot have selected source meshes")
            selected.update(names)
            ordered.append({"part": part, "names": sorted(names), "note": note, "excluded": excluded})
        if not selected:
            raise ValueError("Identify at least one actual source mesh to visualise")
        packet = {"job": job, "digest": proposal_digest, "source": plan["source"],
                  "source_sha256": plan["source_sha256"], "groups": ordered}
        key = digest(packet)
        if data.get("parts_review", {}).get("selection_digest") == key:
            return Image(path=str(checked_review(folder, data)))
        base = folder / "proposals" / proposal_digest
        base.mkdir(exist_ok=True)
        target = base / key
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=base) as tmp:
                output = Path(tmp) / "sheet"
                output.mkdir()
                write(output / "selection.json", packet)
                worker = Path(__file__).with_name("parts_preview.py")
                blender(worker, ["extract", output], output, timeout=720)
                rendered = subprocess.run([sys.executable, "-B", "-I", str(worker), "render", str(output)],
                                          cwd=output, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
                if rendered.returncode:
                    raise ValueError(rendered.stderr.decode("utf-8", "replace")[-3200:])
                (output / "geometry.npz").unlink()
                verify_current(plan)
                output.rename(target)
        if digest(read(target / "selection.json")) != key:
            raise ValueError("Stored selection mismatch")
        png = target / "parts.png"
        if data["stage"] == "approved_pilot":
            history = data.setdefault("prior_approvals", [])
            history.append({"stage": data["stage"], "changed": data["changed"], "digest": data["digest"],
                            "parts_review": data.get("approved_visual")})
        if "composition_decision" in data:
            data.setdefault("composition_history", []).append(data.pop("composition_decision"))
        data.pop("approved_visual", None)
        data.update(stage="awaiting_gate1", changed=now(), parts_review={
            "proposal_digest": proposal_digest, "selection_digest": key, "image_sha256": sha(png),
            "image": str(png), "selection": str(target / "selection.json")})
        write(folder / "state.json", data)
        return Image(path=str(png))


def accept_parts(job, expected, image_sha256, session_id, quote, deferred, message_id=None):
    """Operator-side partial composition decision, authenticated against a displayed OpenCode sheet."""
    if not session_id or not quote or not quote.strip() or not image_sha256:
        raise ValueError("Provide the session, exact operator reply and displayed PNG hash")
    # The isolated Python launcher does not automatically load sibling modules.
    tool_dir = str(Path(__file__).resolve().parent)
    if tool_dir not in sys.path:
        sys.path.append(tool_dir)
    from opencode_decision import verify_chat_decision

    folder = job_dir(job)
    with locked(folder):
        data = read(folder / "state.json")
        if expected != data["digest"]:
            raise ValueError("Stale composition proposal")
        plan = contract(job, data)
        verify_current(plan)
        sheet = checked_review(folder, data)
        review = data["parts_review"]
        if review["image_sha256"] != image_sha256:
            raise ValueError("Composition decision refers to a different image")
        groups = read(sheet.with_name("selection.json"))["groups"]
        by_id = {group["part"]: group for group in groups}
        deferred_ids = set(deferred)
        if len(deferred_ids) != len(deferred) or not deferred_ids <= by_id.keys():
            raise ValueError("Deferred IDs must be distinct part IDs from the displayed sheet")
        deferred_ids.update(group["part"] for group in groups if group.get("excluded"))
        verified_id = verify_chat_decision(session_id, quote, sheet, ROOT)
        if message_id is not None and message_id != verified_id:
            raise ValueError("The user message ID does not match the verified reply")
        receipt = {"scope": "parts_composition", "job": job, "proposal_digest": expected,
                   "selection_digest": review["selection_digest"], "image_sha256": image_sha256,
                   "source_sha256": plan["source_sha256"], "session_id": session_id,
                   "message_id": verified_id, "quote": quote,
                   "accepted_parts": sorted(by_id.keys() - deferred_ids),
                   "deferred_parts": sorted(deferred_ids)}
        prior = data.get("composition_decision")
        if prior and all(prior.get(k) == v for k, v in receipt.items()):
            return state(job)
        if data["stage"] != "awaiting_gate1" or prior:
            raise ValueError("This proposal already has a decision; submit a revised sheet")
        if any(not q.get("answer") for q in plan["parts_list"].get("questions", [])):
            raise ValueError("Resolve the open PartsList questions and resubmit")
        deferred_names = set(data.get("deferred_meshes", []))
        for part, group in by_id.items():
            if part in deferred_ids:
                deferred_names.update(group["names"])
            else:
                deferred_names.difference_update(group["names"])
        recorded = now()
        data.update(stage="parts_accepted", changed=recorded, composition_decision={**receipt, "recorded": recorded},
                    deferred_meshes=sorted(deferred_names))
        write(folder / "state.json", data)
    return state(job)


def decide(action, job, expected, image_sha256=None):
    folder = job_dir(job)
    with locked(folder):
        data = read(folder / "state.json")
        if expected != data["digest"]:
            raise ValueError("Stale approval digest")
        plan = contract(job, data)
        verify_current(plan)
        if action == "approve":
            checked_review(folder, data)
            if image_sha256 != data["parts_review"]["image_sha256"]:
                raise ValueError("Confirm the SHA256 of the shown parts preview")
            if data["stage"] not in {"awaiting_gate1", "parts_accepted"}:
                raise ValueError("Only an awaiting proposal can be approved")
            if any(not q.get("answer") for q in plan["parts_list"].get("questions", [])):
                raise ValueError("Resolve the open PartsList questions and resubmit")
            data["approved_visual"] = dict(data["parts_review"])
        data.update(stage="approved_pilot" if action == "approve" else "declined", changed=now())
        write(folder / "state.json", data)
    return state(job)


class PilotDecision(BaseModel):
    approve: bool = Field(default=False, title="Подтверждаю Gate 1 для указанного пилота")


@mcp.tool()
async def confirm_pilot(job: str, proposal_digest: str, ctx: Context) -> dict:
    """Ask the operator in the connected MCP client to approve the exact pilot and parts via a form. Only an explicitly checked affirmative answer opens the gate. Noninteractive clients may decline/cancel; operator CLI is a fallback."""
    folder = job_dir(job)
    data = read(folder / "state.json")
    if data["stage"] not in {"awaiting_gate1", "parts_accepted"} or data["digest"] != proposal_digest:
        raise ValueError("No matching proposal awaiting approval")
    plan = contract(job, data)
    verify_current(plan)
    image_path = checked_review(folder, data)
    image_sha256 = data["parts_review"]["image_sha256"]
    parts = plan["parts_list"]
    if any(not q.get("answer") for q in parts.get("questions", [])):
        raise ValueError("Resolve the open PartsList questions and resubmit")
    summary = "\n".join(f"• {p['id']} — {p['part_class']}, {p['operation']}" for p in parts["parts"])
    deferred_parts = data.get("composition_decision", {}).get("deferred_parts", [])
    if deferred_parts:
        summary += "\nОтложены оператором и исключены из сборки: " + ", ".join(deferred_parts)
    message = (f"AGR Gate 1. Задание {job}, маршрут {plan['scenario']}.\n"
               f"Исходник {Path(plan['source']).name}, SHA-256 {plan['source_sha256']}\n"
               f"Пилот: {plan['pilot']}\nПарты:\n{summary}\n"
               f"Экспорт пилотного FBX: {'включён' if plan.get('export_fbx') else 'не включён'}.\n"
               f"Версия предложения: {proposal_digest}\n"
               f"Карта партов: {image_path}\nSHA-256 карты: {image_sha256}\n"
               "Разрешить создание только этого фрагмента для визуального просмотра?")
    answer = await ctx.elicit(message, PilotDecision)
    if answer.action == "accept" and answer.data and answer.data.approve is True:
        return decide("approve", job, proposal_digest, image_sha256)
    return {**state(job), "decision": "not_approved"}


@mcp.tool()
def build_pilot(job: str, proposal_digest: str, parts: list[dict], views: list[dict] | None = None,
                deviations: dict[str, str] | None = None) -> dict:
    """Execute a bounded Blender recipe after human Gate 1; saves a numbered .blend, mesh readback and review PNGs. Each row needs part (approved id) and op: 'copy' with names [exact source names], 'box' with center,size [x,y,z] and optional yaw_deg, or 'mesh' with vertices [[x,y,z]], faces [[vertex indices]]. Optional color [r,g,b,a]. Missing approved parts require deviations by id. Optional views [{name,target:[x,y,z],direction:[x,y,z],width_m:float}]. Coordinates in metres. Overview is automatic. Never executes arbitrary Python."""
    folder = job_dir(job)
    with locked(folder):
        data = read(folder / "state.json")
        if data["stage"] not in {"approved_pilot", "awaiting_visual_review"} or proposal_digest != data["digest"]:
            raise ValueError("Human approval of this exact proposal is required")
        sheet = checked_review(folder, data)
        if data.get("approved_visual") != data["parts_review"]:
            raise ValueError("Human approval of the displayed visual selection is required")
        plan = contract(job, data)
        verify_current(plan)
        allowed = {r["id"] for r in plan["parts_list"]["parts"]}
        used = {r.get("part") for r in parts}
        if not used or not used <= allowed or set(deviations or {}) != allowed - used:
            raise ValueError("Build only approved parts and give a reason for every omitted part")
        if any(not v.strip() for v in (deviations or {}).values()):
            raise ValueError("Provide a reason for each deviation")
        selection = read(sheet.with_name("selection.json"))["groups"]
        if used.intersection(g["part"] for g in selection if g.get("excluded")):
            raise ValueError("The recipe includes a part that was excluded at visual approval")
        groups = {g["part"]: set(g["names"]) for g in selection}
        decision = data.get("composition_decision", {})
        if used.intersection(decision.get("deferred_parts", [])) or any(
                groups[part].intersection(data.get("deferred_meshes", [])) for part in used):
            raise ValueError("The recipe includes objects deferred by the operator")
        copies = {}
        operations = {p["id"]: p["operation"] for p in plan["parts_list"]["parts"]}
        for row in parts:
            part = row["part"]
            if row.get("op") == "copy":
                names = row.get("names", [])
                seen = copies.setdefault(part, set())
                if not names or seen.intersection(names) or not set(names) <= groups[part]:
                    raise ValueError(f"{part}: copy only the source meshes shown for this part")
                seen.update(names)
            elif operations[part] == "keep":
                raise ValueError(f"{part}: a keep operation requires the exact approved source meshes")
        for part in copies:
            if copies[part] != groups[part]:
                raise ValueError(f"{part}: the copy set differs from its approved visual selection")
        versions = folder / "versions"
        versions.mkdir(exist_ok=True)
        version = max((int(p.name[1:]) for p in versions.iterdir() if re.fullmatch(r"v\d+", p.name)), default=0) + 1
        target = versions / f"v{version:03d}"
        with tempfile.TemporaryDirectory(dir=folder, prefix=".building-") as tmp:
            output = Path(tmp) / "result"
            output.mkdir()
            write(output / "recipe.json", {"parts": parts, "views": views or [], "deviations": deviations or {}})
            worker = Path(__file__).with_name("blender_pilot.py")
            blender(worker, ["build", plan["source"], output], output)
            blender(worker, ["verify", plan["source"], output], output)
            verify_current(plan)
            metrics = read(output / "readback.json")
            write(output / "evidence.json", {"proposal_digest": proposal_digest, "commit": plan["commit"],
                  "source_sha256": plan["source_sha256"], "output_sha256": sha(output / "pilot.blend"),
                  "created": now(), "deviations": deviations or {}, "metrics": metrics})
            output.rename(target)
        data.update(stage="awaiting_visual_review", version=target.name, changed=now())
        write(folder / "state.json", data)
    return review_result(job, target.name)


def version_dir(job, version):
    if not re.fullmatch(r"v[0-9]{3,}", version):
        raise ValueError("Invalid version")
    return job_dir(job) / "versions" / version


@mcp.tool()
def review_result(job: str, version: str) -> dict:
    """Return verified native metrics, deviations and paths for a saved pilot version; visual acceptance belongs to the user."""
    out = version_dir(job, version)
    evidence = read(out / "evidence.json")
    if sha(out / "pilot.blend") != evidence["output_sha256"]:
        raise ValueError("Output changed since native readback")
    return {**evidence, "scene": str(out / "pilot.blend"), "images": [str(p) for p in sorted(out.glob("*.png"))]}


@mcp.tool()
def export_pilot(job: str, version: str) -> dict:
    """Export the chosen version's pilot FBX only when the human-approved contract includes export_fbx. Reimport independently, compare part/triangle counts and bounds. Local review output only."""
    folder = job_dir(job)
    with locked(folder):
        data = read(folder / "state.json")
        plan = contract(job, data)
        if data["stage"] != "awaiting_visual_review" or not plan.get("export_fbx"):
            raise ValueError("Pilot FBX export requires explicit approval in the proposal and a built pilot")
        verify_current(plan)
        out = version_dir(job, version)
        scene = review_result(job, version)
        if scene["proposal_digest"] != data["digest"]:
            raise ValueError("Version belongs to a different approved scope")
        target = out / "export"
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=out, prefix=".exporting-") as tmp:
                output = Path(tmp) / "result"
                output.mkdir()
                worker = Path(__file__).with_name("blender_pilot.py")
                blender(worker, ["export", out / "pilot.blend", output], output)
                blender(worker, ["verify_fbx", output / "pilot.fbx", output], output)
                measured = read(output / "fbx_readback.json")
                expected = scene["metrics"]["parts"]
                actual = measured["parts"]
                if set(expected) != set(actual):
                    raise ValueError("Pilot FBX did not retain all part identities")
                for part, reference_row in expected.items():
                    row = actual[part]
                    if any(reference_row[k] != row[k] for k in ("objects", "triangles")):
                        raise ValueError(f"Mesh or triangle count changed in exported part {part}")
                    if any(abs(a-b) > max(0.0001, abs(a) * 0.000001) for k in ("min_m", "max_m")
                           for a, b in zip(reference_row[k], row[k], strict=True)):
                        raise ValueError(f"World bounds changed in exported part {part}")
                write(output / "export.json", {"sha256": sha(output / "pilot.fbx"),
                      "blend_sha256": scene["output_sha256"], "commit": plan["commit"],
                      "proposal_digest": data["digest"], "metrics": measured, "created": now(),
                      "status": "pilot_fbx_readback_verified"})
                output.rename(target)
        receipt = read(target / "export.json")
        if receipt["sha256"] != sha(target / "pilot.fbx") or receipt["blend_sha256"] != scene["output_sha256"]:
            raise ValueError("Export changed since verification")
        return {**receipt, "fbx": str(target / "pilot.fbx")}


@mcp.tool()
def preview(job: str, version: str, view: str = "overview") -> Image:
    """Show a saved review image directly to the model."""
    if not re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,50}", view):
        raise ValueError("Invalid view name")
    return Image(path=str(version_dir(job, version) / (view + ".png")))


def accept_wall_plan(job, expected, picture_sha, session_id, quote, message_id=None):
    """Operator entrypoint for permission to measure and build the pictured wall pilot."""
    tool_dir = str(Path(__file__).resolve().parent)
    if tool_dir not in sys.path:
        sys.path.append(tool_dir)
    from opencode_decision import verify_chat_decision
    from wall_workflow import approved_plan_inputs
    if not quote or not quote.strip() or not session_id:
        raise ValueError("Provide the exact operator reply and chat that displayed the wall plan")
    folder = job_dir(job)
    with locked(folder):
        card = read(folder / "state.json")
        if card["digest"] != expected or card["composition_decision"]["session_id"] != session_id:
            raise ValueError("Wrong proposal or OpenCode session")
        scope, _, _, _, image = approved_plan_inputs(folder, card, contract(job, card), sha)
        if picture_sha != scope["picture_sha256"]:
            raise ValueError("Wrong wall plan image")
        reply = verify_chat_decision(session_id, quote, image, ROOT)
        if message_id is not None and message_id != reply:
            raise ValueError("Wrong decision message")
        record = {"scope": scope, "session_id": session_id, "message_id": reply, "quote": quote}
        prior = card.get("wall_construction")
        if prior and all(prior.get(k) == v for k, v in record.items()):
            return prior
        if prior:
            raise ValueError("The job already has a different wall construction decision")
        record["recorded"] = now()
        card["wall_construction"] = record
        card["changed"] = record["recorded"]
        write(folder / "state.json", card)
    return record


if __name__ == "__main__":
    if len(sys.argv) == 1:
        mcp.run()
    elif sys.argv[1] == "record-stage-reply":
        parser = argparse.ArgumentParser(prog="agr_workflow.py record-stage-reply")
        parser.add_argument("job")
        parser.add_argument("stage", choices=["0", "3", "readback"])
        parser.add_argument("--sheet", required=True)
        parser.add_argument("--receipt", required=True)
        parser.add_argument("--session", required=True)
        parser.add_argument("--quote", required=True, help="Verbatim reply the operator sent to the inline sheet")
        command = parser.parse_args(sys.argv[2:])
        try:
            result = record_stage_reply(command.job, command.stage, command.sheet, command.receipt,
                                        command.session, command.quote)
        except (OSError, ValueError) as exc:
            parser.exit(2, f"ERROR: {exc}\n")
        print(json.dumps(result, ensure_ascii=True))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("action", choices=["approve", "decline", "accept-parts", "accept-wall-plan"])
        parser.add_argument("job")
        parser.add_argument("digest")
        parser.add_argument("image_sha256", nargs="?", help="SHA256 of the parts sheet shown to the operator (approve)")
        parser.add_argument("--session", help="OpenCode session ID containing the reviewed sheet and reply")
        parser.add_argument("--message", help="Optional expected user message ID")
        parser.add_argument("--quote", help="Exact operator reply accepting the composition")
        parser.add_argument("--defer", action="append", default=[], help="Part ID deferred in the reply; repeat per group")
        command = parser.parse_args()
        if command.action == "accept-wall-plan":
            if command.defer:
                parser.error("The accepted composition already defines the deferred groups")
            result = accept_wall_plan(command.job, command.digest, command.image_sha256, command.session,
                                      command.quote, command.message)
        elif command.action == "accept-parts":
            result = accept_parts(command.job, command.digest, command.image_sha256, command.session,
                                  command.quote, command.defer, command.message)
        else:
            if command.session or command.message or command.quote or command.defer:
                parser.error("Chat decision options apply only to accept-parts")
            result = decide(command.action, command.job, command.digest, command.image_sha256)
        print(json.dumps(result, ensure_ascii=False, indent=2))
