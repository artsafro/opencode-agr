"""Measure source strips against the adjacent exterior cladding in a horizontal section."""
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from body_run import _run
from wall_workflow import wall_inputs


TOL = 0.0006  # inherited world-coordinate tolerance of the measured K3 wall band


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def facade_axis(center, ring):
    sides = np.roll(ring, -1, axis=0) - ring
    t = sides / np.linalg.norm(sides, axis=1)[:, None]
    along = np.clip(((center-ring)*t).sum(axis=1), 0, np.linalg.norm(sides, axis=1))
    dist = np.linalg.norm(ring+t*along[:, None]-center, axis=1)
    axis = t[dist.argmin()]
    # The accepted ring is counterclockwise: right is outdoors.
    return axis, np.array([axis[1], -axis[0]])


def local_segments(lines, center, axes):
    return (np.asarray(lines) - center) @ np.column_stack(axes)


def section_at(z, strip, cladding, blockers, center, axes, cut, refined=False):
    from shapely.geometry import LineString, MultiPoint
    profile = local_segments(cut(strip, z), center, axes)
    low, high = profile.reshape(-1, 2).min(axis=0), profile.reshape(-1, 2).max(axis=0)
    faces, context = [], []
    for wall, tris in cladding:
        segments = cut(tris, z)
        if not segments:
            continue
        for a, b in local_segments(segments, center, axes):
            context.append((a,b,wall))
            if max(a[0],b[0]) < low[0]-.2 or min(a[0],b[0]) > high[0]+.2:
                continue
            if abs(a[0]-b[0]) < .0001:
                continue
            faces.append((a, b, wall))
    # A cladding reference must physically cross all three stations below the strip.
    # Also sample both shoulders to detect a step, corner or recess beside its edges.
    stations = [low[0]-.002,low[0]+.001,(high[0]+low[0])/2,high[0]-.001,high[0]+.002]
    hits = []
    for u in stations:
        crossings = []
        for a, b, wall in faces:
            if min(a[0], b[0])-1e-8 <= u <= max(a[0], b[0])+1e-8:
                v = a[1]+(u-a[0])*(b[1]-a[1])/(b[0]-a[0])
                if abs(v) <= 2:
                    crossings.append((v,a,b,wall))
        if not crossings:
            return {"z_m": z, "reason": "Нет пересечения облицовки на одной из пяти нормалей"}
        hits.append(max(crossings,key=lambda h:h[0]))
    # Use the observed segment's normal for the dimension, not a global bounding box.
    _, a, b, _ = hits[2]
    tangent = (b-a)/np.linalg.norm(b-a)
    if tangent[0]<0:
        tangent = -tangent
    normal = np.array([-tangent[1],tangent[0]])
    if not refined and abs(normal[0]) > .001:
        if normal[1]<.7:
            return {"z_m":z, "reason":"Попала боковая грань вместо плоскости фасада"}
        basis = np.column_stack(axes)
        return section_at(z,strip,cladding,blockers,center,(basis@tangent,basis@normal),cut,True)
    if abs(normal[0])>.001 or np.ptp([h[0] for h in hits]) > TOL:
        return {"z_m": z, "reason": "Сечение пересекает разные уровни лицевой поверхности"}
    for other, tris in blockers:
        segments = cut(tris,z)
        if not segments:
            continue
        for p,q in local_segments(segments,center,axes):
            if abs(q[0]-p[0])<1e-8:
                continue
            for u,h in zip(stations,hits):
                if min(p[0],q[0])<=u<=max(p[0],q[0]):
                    v=p[1]+(u-p[0])*(q[1]-p[1])/(q[0]-p[0])
                    if h[0]+TOL<v<high[1]+TOL:
                        return {"z_m":z,"reason":"Между планкой и облицовкой есть другой исходный объект","intervening_object":other}
    local = np.column_stack((tangent,normal))
    points = (profile-a) @ local
    origin = float(np.mean(points[:,:,0]))
    points[:,:,0] -= origin
    depth = points[:,:,1]
    # Quantify the actual cladding segments and strip in the same station frame.
    refs = []
    walls = sorted({h[3] for h in hits})
    for p,q,wall in faces:
        if wall in walls and max(abs((p-a)@normal),abs((q-a)@normal))<=TOL:
            refs.append(sorted([float((p-a)@tangent-origin),float((q-a)@tangent-origin)]))
    outlines = []
    footprint = MultiPoint(profile.reshape(-1,2)).convex_hull
    near = None
    for p,q,wall in context:
        pts = (np.array([p,q])-a)@local
        pts[:,0] -= origin
        if wall in walls:
            outlines.append((1000*pts).round(4).tolist())
        # A return/reveal can be much closer than the wall found along the
        # nominated normal. Keep its true source segment rather than attributing
        # the entire air space to the thickness of an ornament on the far wall.
        distance = footprint.distance(LineString([p,q]))
        if near is None or distance < near[0]:
            near=(distance,wall,(1000*pts).round(4).tolist())
    return {"z_m": z, "projection_mm": float(depth.max()*1000),
            "back_mm": float(depth.min()*1000), "width_mm": float(np.ptp(points[:,:,0])*1000),
            "source_walls": walls, "section_mm": (points*1000).round(4).tolist(),
            "reference_segments_mm": (np.array(refs)*1000).round(4).tolist(),
            "wall_section_mm": outlines,
            "nearest_boundary_mm": float(near[0]*1000), "nearest_boundary_wall": near[1],
            "nearest_boundary_segment_mm":near[2],
            "normal_xy": (np.column_stack(axes)@normal).tolist()}


def measurements(strip_data, wall_data, plan, agr):
    sys.path.insert(0,str(agr/"tools/methods/body"))
    try:
        from contours import section_segments
    finally:
        sys.path.pop(0)
    ring = np.asarray(plan["rings"][0]["xy"])
    tri, labels = wall_data["triangles"], wall_data["objects"]
    walls, blockers = [], []
    for i, name in enumerate(wall_data["names"]):
        tris = tri[labels==i]
        target = walls if name.startswith(("Базовая стена Вентфасад","Базовая стена Шт_фасад")) else blockers
        target.append((str(name),tris,tris.min(axis=(0,1))[:2],tris.max(axis=(0,1))[:2]))
    rows = []
    decor, ids = strip_data["triangles"], strip_data["owners"]
    for i,name in enumerate(strip_data["names"]):
        mesh = decor[ids==i]
        lo, hi = mesh.min(axis=(0,1)), mesh.max(axis=(0,1))
        center = (lo[:2]+hi[:2])/2
        axes = facade_axis(center, ring)
        nearby = [(wall,tris) for wall,tris,a,b in walls if np.all(center>=a-2.2) and np.all(center<=b+2.2)]
        obstacles = [(wall,tris) for wall,tris,a,b in blockers if np.all(center>=a-2.2) and np.all(center<=b+2.2)]
        # All vertical breakpoints of the nearby meshes; sample each uninterrupted
        # height band. Do not carry a midheight datum through an opening or band.
        levels = {round(float(z),4) for _,tris in nearby for z in np.unique(tris[:,:,2])
                  if lo[2]+TOL<z<hi[2]-TOL}
        levels = sorted(levels|{float(lo[2]), float(hi[2])})
        sections = [section_at((a+b)/2, mesh, nearby, obstacles, center, axes, section_segments)
                    for a,b in zip(levels,levels[1:]) if b-a>TOL]
        valid = [s for s in sections if "projection_mm" in s]
        row = {"name": str(name), "height_mm": round(float(hi[2]-lo[2])*1000,2),
               "xy_m": center.tolist(), "sections":sections, "class":"review"}
        if valid and len(valid)==len(sections):
            d = max(s["projection_mm"] for s in valid)
            row["max_projection_mm"] = d
            if any(s["projection_mm"] < -TOL*1000 for s in valid):
                row["reason"]="Планка лежит за выбранной лицевой плоскостью; её видимость снаружи не подтверждена"
            elif any(s["back_mm"] > s["nearest_boundary_mm"]+TOL*1000 for s in valid):
                row["class"]="competing_reference"
                row["reason"]="Рядом есть более близкая грань; дальняя плоскость не определяет глубину детали"
            elif all(s["back_mm"] > TOL*1000 for s in valid):
                row["class"]="detached"
                row["reason"]="Между планкой и измеренной гранью есть воздушный зазор; крепление не измерялось"
            elif any(s["back_mm"] > TOL*1000 for s in valid):
                row["reason"]="Планка отделена от опорной грани на части высоты"
            else:
                if d+TOL*1000 < 50:
                    row["class"]="bake"
                elif d-TOL*1000 > 50:
                    row["class"]="geometry"
                else:
                    row["class"]="threshold"
        rows.append(row)
    return rows


def draw_review(path, row, sec, counts):
    from shapely.geometry import LineString, box
    img = Image.new("RGB",(1470,930),"#f3f6f5")
    d = ImageDraw.Draw(img)
    base = Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"
    def font(size,bold=False):
        return ImageFont.truetype(str(base/("arialbd.ttf" if bold else "arial.ttf")),size)
    def label(x,y,text,size=25,color="#173742",bold=False):
        d.text((x,y),text,font=font(size,bold),fill=color)
    label(42,25,"К3   /   Горизонтальный разрез декоративной планки",38,bold=True)
    obj_id=row["name"].rsplit("_",1)[-1]
    label(44,81,f"Планка {obj_id}    ·    этаж +11,100 м    ·    сечение на отметке +{sec['z_m']:.3f} м")
    rect=(42,145,970,790)
    d.rectangle(rect,fill="white",outline="#c7d3d4",width=2)
    depth,back,width=sec["projection_mm"],sec["back_mm"],sec["width_mm"]
    scale=min(6,480/max(90,depth+40))
    cx,cy=475,720
    def xy(x,y):
        return cx+x*scale, cy-y*scale
    bounds=box((rect[0]+2-cx)/scale,(cy-rect[3]+2)/scale,
               (rect[2]-2-cx)/scale,(cy-rect[1]-2)/scale)
    def line(p,q,color,w):
        clipped=LineString([p,q]).intersection(bounds)
        if clipped.geom_type=="LineString" and not clipped.is_empty:
            d.line([xy(*v) for v in clipped.coords],fill=color,width=w)
    for p,q in sec["wall_section_mm"]:
        line(p,q,"#607b85",3)
    if row["class"]=="competing_reference":
        line(*sec["nearest_boundary_segment_mm"],"#a22c58",6)
    for l,r in sec["reference_segments_mm"]:
        line((l,0),(r,0),"#284f67",5)
    for p,q in sec["section_mm"]:
        line(p,q,"#cd662a",6)
    dim_x=min(rect[2]-100, cx+width*scale/2+100)
    x_front,y_front=xy(0,depth)
    for y in [cy,y_front]:
        d.line([(cx,y),(dim_x+10,y)],fill="#818d92",width=1)
        d.line([(dim_x-6,y+4),(dim_x+6,y-4)],fill="#1d3547",width=3)
    d.line([(dim_x,cy),(dim_x,y_front)],fill="#1d3547",width=2)
    def mm(x):
        return f"{x:.1f}".replace(".",",")+" мм"
    label(dim_x+13,(cy+y_front)/2-14,mm(depth),22,bold=True)
    label(62,165,"Улица ↑",23)
    label(995,176,"По нормали к выбранной грани",24,bold=True)
    label(992,215,mm(depth),45,"#a95125",True)
    label(995,298,"От тыльной кромки",23)
    label(995,331,"до облицовки   "+mm(back),24,bold=True)
    label(995,411,"Ширина в плоскости фасада",22)
    label(995,449,mm(width),28,bold=True)
    label(995,533,"Высота планки",23)
    label(995,567,mm(row["height_mm"]),28,bold=True)
    label(995,655,"Оранжевый — планка",22,"#a95125")
    label(995,692,"Синий — сечение облицовки",22,"#284f67")
    label(44,813,"Исходная грань: "+", ".join(sec["source_walls"]),22)
    if row["class"]=="competing_reference":
        label(995,733,"Ближайшая грань: "+mm(sec["nearest_boundary_mm"]),21,"#a22c58")
    label(44,863,row.get("reason","Проверка DEC-06 по измеренному выступу"),23)
    img.save(path)


def measure(folder, card, workspace, agr, blender, sha):
    proposal = read(folder/"proposals"/(card["digest"]+".json"))
    task, _, selection, groups = wall_inputs(folder,{**proposal,"digest":card["digest"]},sha)
    window_task=read(folder/"window-task.json")
    hashes=window_task["hashes"]
    wall=card["wall_workflow"]
    scene=(workspace/wall["working_scene"]).resolve(strict=True)
    plan=(workspace/wall["plan"]).resolve(strict=True)
    wall_mesh=plan.with_name("geometry.npz")
    for key,file in [("working_scene",scene),("plan",plan),("geometry",wall_mesh)]:
        if not file.is_relative_to(folder) or sha(file)!=hashes[key]:
            raise ValueError("K3 source or accepted wall evidence changed: "+key)
    root=folder/"decor-runs"
    root.mkdir(exist_ok=True)
    out=Path(tempfile.mkdtemp(dir=root,prefix="section-"))
    native=Path(__file__).with_name("decor_projection_native.py")
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        mesh=Path(scratch)/"strips.npz"
        _run([blender,"-b","--factory-startup","--disable-autoexec","--offline-mode","-t","2",
              scene,"--python-exit-code","1","--python",native,"--",selection,mesh])
        with np.load(mesh) as strips, np.load(wall_mesh) as walls:
            if list(strips["names"])!=groups["decor"] or list(walls["names"])!=groups["walls"]+groups["windows"]:
                raise ValueError("Native object inventory differs from the accepted selection")
            rows=measurements(strips,walls,read(plan),agr)
    counts=dict(Counter(r["class"] for r in rows))
    measured=sorted([r for r in rows if r["class"] not in ("competing_reference","review")],
                    key=lambda r:r["max_projection_mm"])
    disputed=sorted([r for r in rows if r["class"]=="competing_reference"],key=lambda r:r["max_projection_mm"])
    pages=[]
    examples=[measured[0],measured[-1]] if len(measured)>1 else measured[:]
    if disputed:
        examples.append(disputed[-1])
    for row in examples:
        sec=max(row["sections"],key=lambda v:v["projection_mm"])
        page=out/(row["name"].rsplit("_",1)[-1]+"-section.png")
        draw_review(page,row,sec,counts)
        pages.append(page.relative_to(workspace).as_posix())
    report=out/"projection.json"
    report.write_text(json.dumps({"threshold_mm":50,"tolerance_mm":1000*TOL,
        "scene_sha256":hashes["working_scene"],"selection_sha256":task["selection_sha256"],
        "geometry_sha256":hashes["geometry"],"contours_sha256":sha(agr/"tools/methods/body/contours.py"),
        "counts":counts,"strips":rows},ensure_ascii=False,allow_nan=False),encoding="utf-8")
    return {"status":"measured_for_visual_review","counts":counts,"threshold_mm":50,"tolerance_mm":1000*TOL,
            "measured_range_mm":[round(measured[i]["max_projection_mm"],2) for i in [0,-1]] if measured else [],
            "competing_plane_range_mm":[round(disputed[i]["max_projection_mm"],2) for i in [0,-1]] if disputed else [],
            "unresolved_reasons_by_strip":dict(Counter(
                row.get("reason") or " / ".join(sorted({s["reason"] for s in row["sections"] if "reason" in s}))
                for row in rows if row["class"] in ("review","competing_reference"))),
            "report":report.relative_to(workspace).as_posix(),"review_pages":pages,
            "proposal":"Для отделённых планок предложить сохранение пространственной геометрии и просвета. Дистанция до дальней плоскости при наличии более близкой грани — только вариант замера. Для прилегающих видимых деталей проверить DEC-06 по 50 мм, у порога или при спорной грани отложить решение."}
