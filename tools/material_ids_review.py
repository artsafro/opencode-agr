"""Publish a working-ID review of a verified floor assembly and a single window prototype."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from body_run import _run
from decor_build import _bound_file, _read


RULES = ("jobs/4bk-k3/TASK.md", "standards/material_id_ranges.yaml", "docs/adr/0001-material-ids-are-a-reading-scheme.md",
         "docs/procedure/node-r4-window-glazing.md")


def inputs(folder, card, workspace, sha):
    assembly = card["decor_workflow"]
    trial = card["brick_sample_request"]
    floor = _bound_file(workspace, assembly["scene"], folder / "decor-runs", trial["scene_sha256"], sha)
    if _read(floor.with_name("receipt.json"))["files"]["floor.blend"] != sha(floor):
        raise ValueError("Floor differs from the reviewed assembly")
    anchor = _read(folder / "window-task.json")
    if anchor["proposal"] != card["digest"]:
        raise ValueError("Prototype and wall proposal mismatch")
    plan = _bound_file(workspace, card["wall_workflow"]["plan"], folder / "wall-runs", anchor["hashes"]["plan"], sha)
    windows = card["window_workflow"]
    def window_file(key):
        rel = windows[key]
        return _bound_file(workspace, rel, folder / "window-runs", windows["files"][rel], sha)
    samples = window_file("scene")
    inventory = _read(window_file("inventory"))["types"]
    sample_input = samples.with_name("sample-input.json")
    if [row["measurement"] for row in _read(sample_input)["samples"]] != inventory:
        raise ValueError("Sample placement differs from registered source measurements")
    field = (workspace / card["brick_sample"]["native"]).resolve(strict=True)
    if not field.is_relative_to(folder / "material-runs") or field.name != "native.json":
        raise ValueError("Brick field outside the registered material run")
    if sha(field) != _read(field.with_name("receipt.json"))["files"]["native.json"]:
        raise ValueError("Brick trial evidence changed")
    record = _read(field)
    if record["wall"] != trial["wall"] or record["strip"] != trial["strip"] or not record["geometry_unchanged"]:
        raise ValueError("Trial wall does not belong to this review")
    return floor, samples, plan, field, sample_input


def caption(render, destination, title, palette):
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    heading = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 26)
    label = ImageFont.truetype(str(fonts / "segoeui.ttf"), 21)
    with Image.open(render) as frame:
        width = max(frame.width, 810)
        sheet = Image.new("RGB", (width, frame.height + 67 + 34 * len(palette)), "#edf2f4")
        sheet.paste(frame.convert("RGB"), ((width-frame.width)//2, 50))
        draw = ImageDraw.Draw(sheet)
        draw.text((14, 5), title, font=heading, fill="#1b3547")
        for i, role in enumerate(palette):
            y = frame.height + 60 + 34*i
            draw.rectangle((16, y+3, 38, y+25), fill=tuple(role["rgb"]), outline="#415567")
            draw.text((51, y), f'{role["id"]}   {role["label"]}', font=label, fill="#1b3547")
        sheet.save(destination)


def build(folder, card, workspace, live, blender, sha, write):
    sources = inputs(folder, card, workspace, sha)
    worker = Path(__file__).with_name("material_ids_native.py")
    contract = {name: sha(live / name) for name in RULES}
    etalon = Path("C:/Users/artsafro/Desktop/!3D viz/!А101/63_4BK_vlad/build/blender/typ_module_v004.blend")
    etalon_hash = sha(etalon)
    if etalon_hash != "2c5fed7180203765f82931c9a0357e07eecd39f264a654413a9d1990f0c4109c":
        raise ValueError("K3 reference module changed; verify its finish assignments before transferring them")
    windows = card["window_workflow"]
    rel_inventory = windows["inventory"]
    inventory = _bound_file(workspace, rel_inventory, folder / "window-runs", windows["files"][rel_inventory], sha)
    stamp = [contract, [sha(p) for p in sources], sha(worker), sha(Path(__file__)),
             etalon_hash, sha(inventory), sha(worker.with_name("id_etalon.py"))]
    fingerprint = hashlib.sha256(json.dumps(stamp, sort_keys=True).encode()).hexdigest()
    parent = folder / "material-runs"
    parent.mkdir(exist_ok=True)
    out = parent / ("ids-" + fingerprint[:24])
    pages = ("review.png", "review-detail.png", "review-brick.png")
    artifacts = ("floor-ID-review.blend", "native.json", "overview.png", "detail.png", "brick-field.png", *pages)
    if not out.exists():
        with tempfile.TemporaryDirectory(prefix=".id-review-", dir=parent) as temp:
            stage = Path(temp) / "result"
            _run([blender, "-b", "--factory-startup", "--disable-autoexec", "--offline-mode", "-t", "2",
                  "--python-exit-code", "1", "--python", worker, "--", *sources, stage, etalon, inventory])
            data = _read(stage / "native.json")
            if data["geometry_unchanged"] is not True or data["prototype_copies"] != 1 or not data["counts"]:
                raise ValueError("Native readback did not confirm the scoped ID review")
            if any(data["counts"].get(str(i), 0) <= 0 for i in (1, 3, 9)):
                raise ValueError("Review must show K3 brick ID 1, reveals ID 3 and frame ID 9")
            caption(stage/"overview.png", stage/"review.png", "К3 · Рабочие ID типового этажа", data["palette"])
            caption(stage/"detail.png", stage/"review-detail.png", "К3 · ID проёма и одного образца окна", data["palette"])
            caption(stage/"brick-field.png", stage/"review-brick.png", "К3 · Пробное поле кирпича, ID 1", data["palette"])
            write(stage/"receipt.json", {"fingerprint": fingerprint, "rule_hashes": contract,
                                         "files": {name: sha(stage/name) for name in artifacts}})
            stage.rename(out)
    receipt = _read(out/"receipt.json")
    if receipt["fingerprint"] != fingerprint or any(sha(out/name) != receipt["files"][name] for name in artifacts):
        raise ValueError("ID review evidence differs from its receipt")
    native = _read(out/"native.json")
    rel = out.relative_to(workspace)
    return {"status": "awaiting_material_id_decision", "scene": (rel/artifacts[0]).as_posix(),
            "native": (rel/"native.json").as_posix(), "prototype": native["prototype"],
            "palette": native["palette"], "counts": native["counts"], "unresolved": native["unresolved"],
            "mapping_basis": "K3 job decision in jobs/4bk-k3/TASK.md: 1 brick, 2 ACP RAL 4009, 3 reveals, 4 sill RAL 7024, 9 frames RAL 7024, 10 capsules; 5–8 reserved pending exact split. The K3 decision differs from the general working range hypothesis for reveals and frames. Glass is separate MainGlass; UDIM 1001 is an export rule.",
            "rules": list(RULES), "review_pages": [(rel/name).as_posix() for name in pages]}
