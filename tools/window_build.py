"""Build one review sample per measured type using the AGR VPM library or windowgen."""
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def append_part(dest, piece, offset):
    base = len(dest["verts"])
    dest["verts"].extend([[p[axis]+offset[axis] for axis in range(3)] for p in piece["verts"]])
    dest["faces"].extend([[i+base for i in face] for face in piece["faces"]])
    dest["mat_ids"].extend(piece["mat_ids"])


def generate(wg, entry, row, standard):
    lights = entry["panes_m"]
    sashes = row.get("sash_outer_m", [None] * len(lights))
    if len(sashes) != len(lights):
        raise ValueError("Sash inventory differs from measured glass")
    main = {**entry, "panes_m":[sash or light for sash,light in zip(sashes,lights)]}
    mesh = wg.build_type(main, standard, {"variant":"vpm"})
    if mesh["status"] != "ok" or mesh["dropped_fields"]:
        raise ValueError(f"{entry['id']}: canonical generator rejected measured outer geometry {mesh['why']}")
    frame = wg.part_mesh(mesh,"frame")
    glass = {"verts":[], "faces":[], "mat_ids":[]}
    corrected_fields = []
    maximum_depth = mesh["depth_m"]
    for i, (light,sash) in enumerate(zip(lights,sashes)):
        if not sash:
            face = mesh["faces"][mesh["parts"]["glass"][i]]
            append_part(glass, {"verts":[mesh["verts"][v] for v in face], "faces":[list(range(4))],
                                "mat_ids":[10]}, (0,0,0))
            corrected_fields.append(mesh["fields"][i])
            continue
        x,z,x1,z1 = sash
        width, height = x1-x, z1-z
        front, depth = row["sash_front_m"][i],row["sash_depth_m"][i]
        sides = [light[0]-x, x1-light[2]]
        profile = {"depth_m":depth,"face_m":sum(sides)/2, "face_bottom_m":light[1]-z,
                   "face_top_m":z1-light[3],"impost_m":entry["frame_profile_m"]["impost_m"]}
        if abs(sides[0]-sides[1]) > .002:
            raise ValueError("Asymmetric sash sides require an explicit measured profile")
        inset = {**entry, "id":f"{entry['id']}_sash{i+1}","frame_profile_m":profile,
                 "width_m":width,"height_m":height,"panes_m":[[light[0]-x,light[1]-z,light[2]-x,light[3]-z]]}
        ring = wg.build_type(inset,standard,{"variant":"vpm"})
        if ring["status"] != "ok" or ring["dropped_fields"]:
            raise ValueError(f"{inset['id']}: canonical sash generator rejected measured geometry {ring['why']}")
        offset = (x,front,z)
        append_part(frame,wg.part_mesh(ring,"frame"),offset)
        append_part(glass,wg.part_mesh(ring,"glass"),offset)
        coords = ring["fields"][0][1]
        corrected_fields.append(["glass",[coords[0]+x,coords[1]+z,coords[2]+x,coords[3]+z]])
        maximum_depth = max(maximum_depth,front+depth)
    return mesh, {"frame":frame,"glass":glass},corrected_fields,maximum_depth


def recipes(repo, rows, rejected=None):
    directory = repo / "library/windows"
    evidence = read(repo / "docs/library/EVIDENCE.json")
    assets_root = Path(evidence["root"]) / evidence["current_attempt"]
    module = repo / "adapters/max/agr_tools/windowgen_core.py"
    spec = importlib.util.spec_from_file_location("agr_window_generator", module)
    wg = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(wg)
    finally:
        sys.dont_write_bytecode = previous
    lib = wg.load_library(str(directory))
    standard = lib["standard"]
    tol = standard["criteria"]["same_tol_m"]
    catalogue = read(directory / "catalogue.json")
    rejected = rejected or {}
    result = []
    for row in rows:
        entry = {k: row[k] for k in ("id", "width_m", "height_m", "panes_m")}
        entry.update(role="window", source={"occurrences": row["count"]})
        if row.get("frame_profile_m"):
            entry["frame_profile_m"] = row["frame_profile_m"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", entry["id"]):
            raise ValueError("Invalid sample type ID")
        _, requested = wg.family_of(entry, standard)
        recipe = {"source": "windowgen", "catalogue_matches": [], "clamped_infill_edges": [],
                  "profile": {k: requested[k] for k in ("face_m","impost_m","face_top_m","face_bottom_m","depth_m")}}
        for asset in catalogue["assets"]:
            if asset["status"] != "ready" or asset["confirmation"] != "confirmed":
                continue
            record = lib["by_id"][asset["id"]]
            if record.get("role") != "window" or not wg.same_subdivision(entry, record, tol):
                continue
            if any(row.get("sash_outer_m",[])):
                # Published catalogue VPM meshes have a single plane of frame extrusions.
                # Their unconfirmed sash metadata does not supply native stepped geometry.
                continue
            _, other = wg.family_of(record, standard)
            if any(other[k] is None or v is None or abs(other[k] - v) > tol for k,v in recipe["profile"].items()):
                continue
            variant = asset["variants"]["vpm"]
            asset_path = assets_root / variant["path"]
            recipe["catalogue_matches"].append(asset["id"])
            if asset["id"] in rejected.get(entry["id"],{}):
                continue
            if not asset_path.is_file():
                recipe["library_unavailable"] = str(asset_path)
                continue
            if sha(asset_path) != variant["sha256"]:
                raise ValueError("Library asset changed: " + str(asset_path))
            recipe.update(source="library", asset=asset["id"], path=str(asset_path), size_m=variant["size_m"],
                          fields=wg.fields(record),
                          sha256=variant["sha256"], objects=variant["objects"])
            break
        if recipe["source"] == "windowgen":
            mesh,parts,fields,depth = generate(wg,entry,row,standard)
            error = max(abs(a-b) for (_, coords), light in zip(fields,row["panes_m"]) for a,b in zip(coords,light))
            if error > .0021:
                raise ValueError(f"{entry['id']}: generated clear light differs from the measured outline by {error:.4f} m")
            recipe.update(parts=parts, fields=fields, size_m=[entry["width_m"],depth,entry["height_m"]],
                          clamped_infill_edges=mesh["clamped_infill_edges"])
        recipe["rejected_assets"] = rejected.get(entry["id"],{})
        result.append({"measurement": row, "recipe": recipe})
    return result, {"generator_sha256": sha(module), "catalogue_sha256": sha(directory / "catalogue.json"),
                    "catalogue_count": len(catalogue["assets"]), "library_inputs": lib["sha256"]}


def section_panel(lines, front, label, caption):
    panel = Image.new("RGB",(604,164),"#ffffff")
    draw = ImageDraw.Draw(panel)
    # Equal physical scale along the depth and height axes in both comparisons.
    scale = min(560/(front+.20), 148/.36)
    origin = (35, 8+.12*scale)
    for key, colour in (("wall","#7f8f93"),("frame","#273d47"),("glass","#1384a5")):
        for a,b in lines.get(key,[]):
            draw.line([(origin[0]+x*scale, origin[1]-z*scale) for x,z in (a,b)], fill=colour,width=2)
    draw.rectangle((260,0,604,164),fill="white")
    draw.text((270,12),"Сечение верхнего узла",font=label,fill="#183440")
    draw.text((270,43),caption,font=label,fill="#465d66")
    draw.text((270,75),"Слева — улица",font=label,fill="#465d66")
    draw.line((270,128,270+.1*scale,128), fill="#465d66",width=2)
    draw.text((320,114),"100 мм",font=label,fill="#465d66")
    return panel


def make_pages(out, samples, native):
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    title = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 27)
    label = ImageFont.truetype(str(fonts / "segoeui.ttf"), 19)
    pages = []
    for i in range(0, len(samples), 3):
        group = samples[i:i+3]
        image = Image.new("RGB", (1256, 94+618*len(group)), "#f2f5f6")
        draw = ImageDraw.Draw(image)
        draw.text((16,10), "Окна типового этажа · образцы для согласования", font=title, fill="#182c34")
        draw.text((16,52), "Исходное окно и исходные стены", font=label, fill="#354b55")
        draw.text((636,52), "Образец в смоделированной стене", font=label, fill="#354b55")
        for j, sample in enumerate(group):
            row, recipe = sample["measurement"], sample["recipe"]
            key, y = row["id"], 84+j*618
            for x, suffix in [(16,"source"),(636,"sample")]:
                with Image.open(out / f"{key}-{suffix}.png") as src:
                    image.paste(src.convert("RGB").resize((604,316),Image.Resampling.LANCZOS), (x,y))
            w,h = (round(1000*row[k]) for k in ("width_m","height_m"))
            method = recipe.get("asset", "AGR windowgen")
            draw.text((16,y+320), f"{key}   {w} × {h} мм   ·   {row['count']} шт. на этаже   ·   {method}", font=title, fill="#182c34")
            gaps = " / ".join(str(round(1000*row["clearances_m"][k])) for k in ("left","right","bottom","top"))
            draw.text((16,y+360), f"Зазор слева / справа / снизу / сверху: {gaps} мм    ·    Заглубление рамы {round(1000*row['front_setback_m'])} мм", font=label, fill="#354b55")
            rebate = row.get("reveal_back_to_frame_m")
            info = "Минус означает нахлёст на кромку проёма."
            if rebate is not None:
                info += f"   От конца откоса до рамы {round(1000*rebate)} мм."
            if row.get("clearances_m", {}).get("bottom", 0) > .002:
                info += "   Нижний зазор оставлен под отдельный узел."
            draw.text((16,y+390), info, font=label, fill="#354b55")
            report = native["samples"][i+j]
            for x,phase,caption in [(16,"source","Стеклопакет источника"),(636,"sample","Плоскость стекла по D322")]:
                inset = section_panel(report[phase+"_head_section"], row["front_setback_m"], label, caption)
                image.paste(inset,(x,y+425))
        name = "review.png" if not pages else f"review-{len(pages)+1:02d}.png"
        image.save(out / name)
        pages.append(name)
    return pages


def native_worker(blender, packet, log, *flags):
    worker = Path(__file__).with_name("window_build_native.py")
    with log.open("wb") as output:
        proc = subprocess.run([str(blender), "-b","-noaudio","--factory-startup","--disable-autoexec",
                               "--offline-mode","-t","2","--python-exit-code","3",
                               "--python", str(worker), "--", str(packet.resolve()), *flags],
                              stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,timeout=1200,
                              env={**os.environ,"PYTHONUNBUFFERED":"1","PYTHONUTF8":"1"})
    if proc.returncode:
        raise ValueError(log.read_text(encoding="utf-8",errors="replace")[-3200:])


def check_library_compatibility(blender, samples, out):
    candidates = [s for s in samples if s["recipe"]["source"]=="library"]
    if not candidates:
        return {}
    out.mkdir(exist_ok=False)
    packet = out/"candidates.json"
    packet.write_text(json.dumps(candidates,ensure_ascii=False),encoding="utf-8")
    native_worker(blender,packet,out/"blender.log","--probe")
    return read(out/"rejected.json")


def run_windows(*, agr_root, blender, types, source_scene, body_scene, wall_names, out):
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    if any(out.iterdir()):
        raise ValueError("Window sample output directory must be new or empty")
    rows = read(types)["types"]
    if not rows or len({r["id"] for r in rows}) != len(rows) or len({r["representative"] for r in rows}) != len(rows):
        raise ValueError("Each measured type needs one unique representative")
    rejected = {}
    iteration = 0
    while True:
        samples, inputs = recipes(Path(agr_root), rows, rejected)
        refusals = check_library_compatibility(blender,samples,out/f"library-{iteration+1}")
        if not refusals:
            break
        for key, reasons in refusals.items():
            rejected.setdefault(key,{}).update(reasons)
        iteration += 1
    inputs.update(types_sha256=sha(types), source_scene_sha256=sha(source_scene), body_scene_sha256=sha(body_scene))
    request = {"samples": samples, "inputs": inputs, "wall_names": list(wall_names),
               "source_scene": str(Path(source_scene).resolve()), "body_scene": str(Path(body_scene).resolve())}
    packet = out / "sample-input.json"
    packet.write_text(json.dumps(request, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    native_worker(blender, packet, out/"blender.log")
    native = read(out/"native.json")
    if len(native["samples"]) != len(rows):
        raise ValueError("Incomplete native sample readback")
    pages = make_pages(out, samples, native)
    return {"scene":"samples.blend", "review":pages[0], "review_pages":pages, "native":"native.json",
            "types":len(rows), "samples":len(rows), "stage":"awaiting_visual_review"}
