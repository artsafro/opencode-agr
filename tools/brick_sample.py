"""Versioned material trial on the registered exterior wall patch of the reviewed floor."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from body_run import _run
from decor_build import _bound_file, _read


def inputs(folder, card, workspace, inbox, sha):
    request = card["brick_sample_request"]
    if not request.get("decision") or request["tile_mm"] != [280, 85]:
        raise ValueError("No approved 280 × 85 mm trial on this job")
    assembly = card["decor_workflow"]
    floor = _bound_file(workspace, assembly["scene"], folder / "decor-runs", request["scene_sha256"], sha)
    receipt = _read(floor.with_name("receipt.json"))
    if receipt["files"]["floor.blend"] != request["scene_sha256"]:
        raise ValueError("Registered floor differs from assembly receipt")
    approval = card["decor_decision"]
    if assembly["source_report"] != approval["report"]:
        raise ValueError("Floor assembly and decor decision use different source selections")
    report_file = _bound_file(workspace, approval["report"], folder / "decor-runs", approval["report_sha256"], sha)
    report = _read(report_file)
    strip = next((s for s in report["strips"] if s["name"] == request["strip"]), None)
    if strip is None or strip["class"] != approval["accepted_class"]:
        raise ValueError("Selected strip was not approved in this assembly")
    sections = strip["sections"]
    if not sections or any(s["source_walls"] != [request["wall"]] for s in sections):
        raise ValueError("Wall is not the verified exterior reference of this strip")
    normal = sections[0]["normal_xy"]
    if any(s["normal_xy"] != normal for s in sections):
        raise ValueError("Target wall needs per-section normals")
    mesh = Path(card["wall_workflow"]["plan"]).with_name("geometry.npz")
    geometry = _bound_file(workspace, mesh, folder / "wall-runs", report["geometry_sha256"], sha)
    swatch = _bound_file(inbox, request["swatch"], inbox / "ТЗ_Архитекторы", request["swatch_sha256"], sha)
    with Image.open(swatch) as image:
        rgb = list(image.convert("RGB").getpixel(tuple(request["swatch_pixel"])))
    packet = dict(wall=request["wall"], strip=strip["name"], normal_xy=normal, color_srgb=rgb,
                  swatch_reference=request["swatch"], tile_mm=request["tile_mm"], ral=request["ral"])
    return floor, geometry, packet


def comparison(out, packet):
    with Image.open(out / "before.png") as before, Image.open(out / "after.png") as after:
        if before.size != after.size or before.convert("RGB").tobytes() == after.convert("RGB").tobytes():
            raise ValueError("Before and after must show a visible trial with matching dimensions")
        w, h = before.size
        sheet = Image.new("RGB", (2*w + 36, h + 85), "#edf2f4")
        font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        title = ImageFont.truetype(str(font_dir / "segoeuib.ttf"), 24)
        label = ImageFont.truetype(str(font_dir / "segoeui.ttf"), 19)
        draw = ImageDraw.Draw(sheet)
        draw.text((12, 4), f"Проба плитки 280 × 85 мм · RAL {packet['ral']} · стена {packet['wall'].rsplit('_',1)[-1]}", fill="#203640", font=title)
        for x, name, frame in ((12,"До пробы",before), (w+24,"После пробы",after)):
            draw.text((x, 42), name, fill="#374e58", font=label)
            sheet.paste(frame.convert("RGB"), (x, 72))
        sheet.save(out / "comparison.png")


def build(folder, card, workspace, inbox, blender, sha, write):
    floor, geometry, packet = inputs(folder, card, workspace, inbox, sha)
    worker = Path(__file__).with_name("brick_sample_native.py")
    identity = [card["brick_sample_request"], packet, sha(worker), sha(Path(__file__)), sha(geometry)]
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    runs = folder / "material-runs"
    runs.mkdir(exist_ok=True)
    out = runs / ("brick-" + fingerprint[:24])
    artifacts = ("floor.blend", "before.png", "after.png", "comparison.png", "native.json")
    if not out.exists():
        with tempfile.TemporaryDirectory(prefix=".brick-", dir=runs) as tmp:
            stage = Path(tmp)
            write(stage / "request.json", packet)
            trial = stage / "result"
            _run([blender, "-b", "--factory-startup", "--disable-autoexec", "--offline-mode", "-t", "2",
                  "--python-exit-code", "1", "--python", worker, "--", floor, geometry, stage/"request.json", trial])
            result = _read(trial / "native.json")
            if (result["wall"] != packet["wall"] or result["strip"] != packet["strip"]
                    or result["brick_mm"] != packet["tile_mm"] or not result["selected_polygons"]
                    or result["geometry_unchanged"] is not True):
                raise ValueError("Native verification did not confirm the requested trial")
            comparison(trial, packet)
            write(trial / "receipt.json", {"fingerprint":fingerprint,"files":{name:sha(trial/name) for name in artifacts}})
            trial.rename(out)
    receipt = _read(out / "receipt.json")
    if receipt["fingerprint"] != fingerprint or any(sha(out/name) != receipt["files"][name] for name in artifacts):
        raise ValueError("Saved trial evidence has changed")
    path = out.relative_to(workspace)
    return dict(status="awaiting_visual_review", scene=(path/"floor.blend").as_posix(),
                review=(path/"comparison.png").as_posix(), native=(path/"native.json").as_posix(),
                parameters=packet, scope="Operator-selected material trial on one wall patch")
