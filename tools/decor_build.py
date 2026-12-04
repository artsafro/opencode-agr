"""Build only the subset of decor approved in a hash-bound measurement report."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from body_run import _run
from wall_workflow import wall_inputs


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _bound_file(root, path, scope, expected, sha):
    file = (root / path).resolve(strict=True)
    if not file.is_relative_to(scope) or sha(file) != expected:
        raise ValueError(f"Registered decor input changed: {file.name}")
    return file


def _comparison(out, detail):
    with Image.open(out / "source.png") as source, Image.open(out / "detail.png") as modeled:
        if source.size != modeled.size:
            raise ValueError("Source and result previews differ in dimensions")
        width, height = source.size
        sheet = Image.new("RGB", (2 * width + 36, height + 92), "#eff4f5")
        draw = ImageDraw.Draw(sheet)
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        title = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 25)
        label = ImageFont.truetype(str(fonts / "segoeui.ttf"), 20)
        draw.text((12, 6), f"К3 · планка {detail.rsplit('_', 1)[-1]}", font=title, fill="#20363f")
        for x, name, frame in [(12, "Исходник", source), (24 + width, "Сборка типового этажа", modeled)]:
            draw.text((x, 43), name, font=label, fill="#304951")
            sheet.paste(frame.convert("RGB"), (x, 75))
        sheet.save(out / "comparison.png")


def inputs(folder, card, proposal, workspace, sha):
    approval = card.get("decor_decision", {})
    if not approval.get("decision") or not approval.get("accepted_class"):
        raise ValueError("The job has no recorded decision on its measured decor")
    report_file = _bound_file(workspace, approval["report"], folder / "decor-runs",
                              approval["report_sha256"], sha)
    report = _read(report_file)
    task, _, _, groups = wall_inputs(folder, {**proposal, "digest": card["digest"]}, sha)
    if report["selection_sha256"] != task["selection_sha256"]:
        raise ValueError("Decor report is bound to another source selection")
    wall = card["wall_workflow"]
    anchor = _read(folder / "window-task.json")
    if anchor["proposal"] != card["digest"] or report["scene_sha256"] != anchor["hashes"]["working_scene"]:
        raise ValueError("Decor report is bound to another wall version")
    base = _bound_file(workspace, wall["scene"], folder, anchor["hashes"]["scene"], sha)
    source = _bound_file(workspace, wall["working_scene"], folder, report["scene_sha256"], sha)
    rows = report["strips"]
    if sorted(row["name"] for row in rows) != sorted(groups["decor"]):
        raise ValueError("Decor measurements differ from the floor inventory")
    accepted = [row for row in rows if row["class"] == approval["accepted_class"]]
    if (len(accepted) != approval["accepted_count"] or len(rows) - len(accepted) != approval["deferred_count"]
            or not accepted):
        raise ValueError("Decor selection differs from the recorded decision")
    detail = min(accepted, key=lambda row: row["max_projection_mm"])
    section = max(detail["sections"], key=lambda sec: sec["projection_mm"])
    packet = {"names": [row["name"] for row in accepted], "detail": detail["name"],
              "normal_xy": section["normal_xy"], "context": groups["walls"],
              "strip_datums": {row["name"]: [{key: sec[key] for key in ("z_m", "normal_xy", "back_mm")}
                                              for sec in row["sections"]] for row in accepted}}
    return base, source, packet, approval, anchor["hashes"]["scene"]


def build(folder, card, proposal, workspace, blender, sha, write):
    base, source, packet, approval, base_sha = inputs(folder, card, proposal, workspace, sha)
    native = Path(__file__).with_name("decor_build_native.py")
    identity = [base_sha, approval, packet, sha(native), sha(Path(__file__))]
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    parent = folder / "decor-runs"
    out = parent / ("assembly-" + fingerprint[:24])
    artifacts = ("floor.blend", "overview.png", "source.png", "detail.png", "comparison.png", "native.json")
    if not out.exists():
        with tempfile.TemporaryDirectory(dir=parent, prefix=".assembling-") as tmp:
            stage = Path(tmp)
            write(stage / "packet.json", packet)
            result = stage / "result"
            _run([blender, "-b", "--factory-startup", "--disable-autoexec", "--offline-mode", "-t", "2",
                  "--python-exit-code", "1", "--python", native, "--", base, source, stage / "packet.json", result])
            evidence = _read(result / "native.json")
            if (sorted(evidence["added_names"]) != sorted(packet["names"]) or evidence["base_unchanged"] is not True
                    or evidence["detail"] != packet["detail"] or not 0 <= evidence["max_world_error_m"] <= 1e-5):
                raise ValueError("Native readback differs from the accepted geometry or floor")
            _comparison(result, packet["detail"])
            write(result / "receipt.json", {"fingerprint": fingerprint,
                  "files": {name: sha(result / name) for name in artifacts}})
            result.rename(out)
    receipt = _read(out / "receipt.json")
    if (receipt["fingerprint"] != fingerprint or
            any(sha(out / name) != receipt["files"][name] for name in artifacts)):
        raise ValueError("Saved decor review evidence changed")
    path = out.relative_to(workspace)
    return {"status": "awaiting_visual_review", "scene": (path / "floor.blend").as_posix(),
            "source_report": approval["report"], "accepted_count": len(packet["names"]),
            "deferred_count": approval["deferred_count"], "detail": packet["detail"],
            "clearance_summary": _read(out / "native.json")["clearance_summary"],
            "native_readback": (path / "native.json").as_posix(),
            "review_pages": [(path / name).as_posix() for name in ("overview.png", "comparison.png")]}
