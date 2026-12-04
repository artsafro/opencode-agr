"""Build a dimensioned, native source/body comparison for the largest sill/head reduction."""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from PIL import Image, ImageDraw, ImageFont

from body_run import _run


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def draw_sheet(out, row, count):
    data = json.loads((out / "section.json").read_bytes())
    canvas = Image.new("RGB", (1680, 1200), "#f2f5f5")
    pen = ImageDraw.Draw(canvas)
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    def font(size):
        return ImageFont.truetype(str(fonts / "segoeui.ttf"), size)
    title, heading, label, small = map(font, (38, 27, 22, 18))
    def text(pos, value, face=label, fill="#162f39"):
        pen.text(pos, value, font=face, fill=fill)
    delta = round(1000*(data["source"]["depths"]["sill"]-data["model"]["depths"]["sill"]))
    text((36,17), "Глубина откосов · разрез через середину проёма", title)
    text((36,76), f"{row['window']}     ·     +{row['bottom_m']:.3f} … +{row['top_m']:.3f} м     ·     проёмов с таким расхождением: {count}")
    for left, key, caption in ((32,"source","Исходные стены"),(853,"model","Построенная модель")):
        text((left,123), caption, heading)
        with Image.open(out / (key+".png")) as im:
            canvas.paste(im.convert("RGB").resize((790,437),Image.Resampling.LANCZOS), (left,165))
        # Draw actual mesh/plane intersections with identical horizontal and vertical scale.
        panel = Image.new("RGB", (790, 478), "white")
        p = ImageDraw.Draw(panel)
        sill, head = row["bottom_m"],row["top_m"]
        scale = 315/(head-sill)
        origin, bottom = 258, 366
        def point(x,z):
            return origin+scale*x, bottom-scale*(z-sill)
        for a,b in data[key]["segments"]:
            p.line([point(*a),point(*b)], fill="#586a70", width=2)
        p.line((origin,15,origin,465),fill="#9babb0",width=1)
        p.text((20,11),"Снаружи",font=small,fill="#52626b")
        p.text((503,11),"Внутрь здания →",font=small,fill="#52626b")
        for side,z,dy in (("head", head,34),("sill",sill,-40)):
            d=data[key]["depths"][side]
            x1,y=point(0,z)
            x2,_=point(d,z)
            color="#006a77" if key=="model" else "#994916"
            p.line((x1,y,x2,y), fill=color,width=5)
            p.line((x1,y+dy,x2,y+dy),fill=color,width=2)
            for x in (x1,x2):
                p.line((x,y,x,y+dy),fill=color,width=1)
                p.line((x-4,y+dy+4,x+4,y+dy-4),fill=color,width=2)
            desc="Верхний откос" if side=="head" else "Нижний откос"
            p.text((max(x2+8,366),y+dy-17),f"{desc}   {round(1000*d)} мм",font=label,fill=color)
        p.text((20,440),"Вертикаль — отметки, горизонталь — глубина от фасадной плоскости",font=small,fill="#52626b")
        canvas.paste(panel, (left,659))
    text((36,612),"Разрез А–А  ·  общий масштаб для исходника и модели",heading)
    text((36,1149),f"Нижний откос короче на {delta} мм. Размеры сняты по линиям пересечения сохранённых стен с секущей плоскостью.")
    canvas.save(out / "review.png")


def review(folder, card, output_root=None):
    """Called under the job lock. output_root is only for isolated validation."""
    from agr_workflow import BLENDER
    folder = Path(folder).resolve()
    root = folder.parent.parent
    work = card["wall_workflow"]
    if work["job"] != folder.name or work["status"] != "awaiting_wall_visual_review":
        raise ValueError("A built wall review is required")
    def artifact(key):
        path=(root / work[key]).resolve(strict=True)
        if not path.is_relative_to(folder):
            raise ValueError("Wall input outside this job")
        return path
    model, scene, measured, bp = map(artifact, ("scene","working_scene","evidence","plan"))
    run = model.parents[2]
    ledger = json.loads((run/"checkpoints.json").read_bytes())
    for path,stage,name in ((model,"build","body/body.blend"),(measured,"measure","measurements.json"),(bp,"measure","BodyPlan.json")):
        step=ledger[stage]
        if path != run/step["dir"]/name or sha(path) != step["files"][name]:
            raise ValueError(f"Changed checkpoint input: {name}")
    scope=card["wall_construction"]["scope"]
    if sha(scene) != scope["scene_sha256"]:
        raise ValueError("Source floor differs from accepted construction source")
    measurements=json.loads(measured.read_bytes())
    select=Path(card["parts_review"]["selection"]).resolve(strict=True)
    if not select.is_relative_to(folder) or sha(select) != measurements["selection_sha256"] or measurements["plan_sha256"] != sha(bp):
        raise ValueError("Measured parts selection or plan changed")
    selection=json.loads(select.read_bytes())
    walls=next(g["names"] for g in selection["groups"] if g["part"] == scope["groups"]["walls"])
    rows=measurements["openings"]
    gaps=[round(1000*(r["source_face_depths_m"]["sill"]-r["reveal_m"])) for r in rows]
    largest=max(gaps)
    if largest <= 0:
        raise ValueError("No reduced lower reveal in these measurements")
    row=next(r for r,gap in zip(rows,gaps) if gap==largest)
    plan=json.loads(bp.read_bytes())
    packet={"row":row,"source":str(scene),"model":str(model),"walls":walls,"ring":plan["rings"][row["ring"]]["xy"]}
    worker=Path(__file__).with_name("reveal_review_native.py")
    key=hashlib.sha256("".join(sha(p) for p in (model,scene,measured,bp,worker,Path(__file__),worker.with_name("body_readback.py"))).encode()).hexdigest()[:20]
    base=output_root if output_root is not None else run/"reveals"
    base=Path(base)
    base.mkdir(parents=True,exist_ok=True)
    dest=base/key
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            stage=Path(tmp)/"review"
            stage.mkdir()
            request=Path(tmp)/"input.json"
            request.write_text(json.dumps(packet,ensure_ascii=False),encoding="utf-8")
            _run([BLENDER,"-b","--factory-startup","--disable-autoexec","--offline-mode","-t","2",
                  "--python-exit-code","2","--python",worker,"--",request,stage])
            draw_sheet(stage,row,gaps.count(largest))
            native=json.loads((stage/"section.json").read_bytes())
            report={"window":row["window"],"difference_mm":largest,"tie_count":gaps.count(largest),"total_openings":len(rows),
                    "source_depths_mm":{k:round(1000*v) for k,v in native["source"]["depths"].items()},
                    "model_depths_mm":{k:round(1000*v) for k,v in native["model"]["depths"].items()},
                    "source_scene_sha256":scope["scene_sha256"],"model_scene_sha256":sha(model),
                    "image_sha256":sha(stage/"review.png")}
            (stage/"report.json").write_text(json.dumps(report,ensure_ascii=False),encoding="utf-8")
            stage.rename(dest)
    report=json.loads((dest/"report.json").read_bytes())
    image=dest/"review.png"
    if sha(image)!=report["image_sha256"]:
        raise ValueError("Saved review sheet changed")
    return {**report,"image":str(image)}
