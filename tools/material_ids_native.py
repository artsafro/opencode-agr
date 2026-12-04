"""Build a working-face-ID review from an accepted floor, a trial field and one window exemplar."""
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from body_readback import camera, setup, station
from decor_build_native import load, world_vertices


PALETTE = {
    0: ("Финиш требует уточнения", [209, 115, 164]),
    1: ("Кирпич Bricks1", [222, 105, 49]),
    2: ("АКП RAL 4009", [118, 100, 191]),
    3: ("Откос проёма", [242, 199, 68]),
    4: ("Отлив RAL 7024 · резерв", [98, 100, 107]),
    "MainGlass": ("Стекло · отдельный материал", [57, 178, 222]),
    9: ("Оконная рама RAL 7024", [44, 104, 76]),
    10: ("Капсулы · резерв", [114, 101, 171]),
}
SAMPLE = "W-e1d68591"
TOL = .001


def fingerprint(mesh_obj):
    h = hashlib.sha256(world_vertices(mesh_obj).tobytes())
    for face in mesh_obj.data.polygons:
        h.update(np.asarray(tuple(face.vertices), dtype=np.int32).tobytes())
    for layer in mesh_obj.data.uv_layers:
        uv = np.empty(2 * len(mesh_obj.data.loops), dtype=np.float32)
        layer.uv.foreach_get("vector", uv)
        h.update(uv.tobytes())
    return h.hexdigest()


def aperture_roles(body, plan):
    """Match a native face to a measured opening only when its complete quad is on its tube."""
    xyz = world_vertices(body)
    levels = [plan["z0"] + x for x in plan["loops"] + [plan["step"]]]
    roles = {}
    windows = []
    for wi, (ri, left, right, low, high, depth) in enumerate(plan["windows"]):
        pts = plan["rings"][ri]["xy"]
        a, _ = station(pts, left)
        b, _ = station(pts, right)
        a, b = np.array(a)[:2], np.array(b)[:2]
        length = np.linalg.norm(b - a)
        t = (b - a) / length
        n = np.array([-t[1], t[0]])
        bound = (levels[low], levels[high])
        counts = Counter()
        for f in body.data.polygons:
            q = xyz[list(f.vertices)]
            uv = (q[:, :2] - a) @ np.column_stack((t,n))
            u,v = uv.T
            z = q[:,2]
            if (u.min() < -TOL or u.max() > length+TOL or z.min() < bound[0]-TOL
                    or z.max() > bound[1]+TOL or abs(v.min()) > TOL or abs(v.max()-depth) > TOL):
                continue
            if np.abs(u).max()<TOL:
                role="jamb_left"
            elif np.abs(u-length).max()<TOL:
                role="jamb_right"
            elif np.abs(z-bound[0]).max()<TOL:
                role="sill"
            elif np.abs(z-bound[1]).max()<TOL:
                role="head"
            else:
                continue
            if f.index in roles:
                raise ValueError("Overlapping opening evidence")
            roles[f.index] = (wi,role)
            counts[role]+=1
        if set(counts) != {"head","sill","jamb_left","jamb_right"}:
            raise ValueError(f"Unresolved reveal geometry for opening {wi}: {counts}")
        windows.append(dict(index=wi, roles=dict(counts), s0=left, s1=right))
    return roles, windows


def brick_field(body, trial):
    if body.name != "SM_Body_Main" or len(body.data.polygons) != trial["wall_polygons"]:
        raise ValueError("Brick field belongs to a different wall mesh")
    xyz=world_vertices(body)
    field=set(trial["selected_indices"])
    u0,u1,z0,z1=trial["local_field_bounds_m"]
    area=0.
    for fi in field:
        f=body.data.polygons[fi]
        q=xyz[list(f.vertices)]
        u=q@trial["world_tangent"]
        z=q[:,2]
        if (np.abs(q@trial["normal"] - trial["plane_depth_m"]).max()>TOL
                or u.min()<u0-TOL or u.max()>u1+TOL or z.min()<z0-TOL or z.max()>z1+TOL):
            raise ValueError("Brick trial overlaps only part of an accepted quad; an ID boundary is required")
        area+=abs(float(u@np.roll(z,-1) - z@np.roll(u,-1)))/2
    if not field or abs(area-(u1-u0)*(z1-z0))>.002:
        raise ValueError("Selected brick polygons do not tile the measured field")
    return field


def make_palette():
    result={}
    for k,(label,rgb) in PALETTE.items():
        mat=bpy.data.materials.new(f"Review ID {k} • {label}")
        def linear(c):
            v=c/255
            return v/12.92 if v<.04045 else ((v+.055)/1.055)**2.4
        mat.diffuse_color=tuple(linear(c) for c in rgb)+(1.,)
        mat["agr_finish_id"]=k
        mat["review_only"]=True
        result[k]=mat
    return result


def assign(obj, ids, materials):
    """FACE finish_id is authoritative for unassigned (0 has no Blender slot index)."""
    mesh=obj.data
    if mesh.users>1:
        obj.data=mesh=mesh.copy()
    mesh.materials.clear()
    used=set(ids)
    positive=max(used)
    for slot in range(1,positive+1):
        mesh.materials.append(materials[slot] if slot in used else None)
    if 0 in used:
        mesh.materials.append(materials[0])
    prev=mesh.attributes.get("finish_id")
    if prev: mesh.attributes.remove(prev)
    attr=mesh.attributes.new("finish_id","INT","FACE")
    attr.data.foreach_set("value", np.asarray(ids,dtype=np.int32))
    slots=np.asarray([i-1 if i>0 else positive for i in ids],dtype=np.int32)
    mesh.polygons.foreach_set("material_index",slots)
    mesh.update()


def run(base, windows_scene, body_plan, trial_report, samples_json, out, etalon=None, inventory=None):
    if out.exists(): raise ValueError("Expected a fresh review output")
    plan=json.loads(body_plan.read_bytes())
    trial=json.loads(trial_report.read_bytes())
    sample=next(x for x in json.loads(samples_json.read_bytes())["samples"] if x["measurement"]["id"]==SAMPLE)
    proto=sample["measurement"]
    scene=load(base)
    meshes={o.name:o for o in scene.objects if o.type=="MESH"}
    all_names=set(scene.objects.keys())
    body=meshes["SM_Body_Main"]
    strips=set(meshes)-{body.name}
    if len(strips)!=36: raise ValueError("Expected 36 reviewed strips")
    geo={n:fingerprint(o) for n,o in meshes.items()}
    roles,apertures=aperture_roles(body,plan)
    field=brick_field(body,trial)
    if field.intersection(roles): raise ValueError("Brick plane overlaps a reveal")
    reference_ids,reference_report={},None
    if etalon is not None:
        if inventory is None:
            raise ValueError("Reference mapping needs the registered opening inventory")
        from id_etalon import match
        reference_ids,reference_report=match(body,etalon,inventory)
        if any(i < 0 or i >= len(body.data.polygons) or k not in {1,2} for i,k in reference_ids.items()):
            raise ValueError("Invalid reference face mapping")
        conflict=[i for i in field if reference_ids.get(i,1)!=1]
        if conflict:
            raise ValueError(f"Reference coating conflicts with local brick trial: {conflict}")
    sample_wins=[r["index"] for r in apertures if abs(r["s0"]-proto["s0"])<TOL and abs(r["s1"]-proto["s1"])<TOL]
    if len(sample_wins)!=1: raise ValueError("Expected exactly one opening matching the sample")
    palette=make_palette()
    records={}
    face_ids=[]
    for f in body.data.polygons:
        k,role,status=0,"facade_finish_pending","unknown"
        winidx=None
        if f.index in reference_ids and f.index not in roles:
            k,role,status=reference_ids[f.index],"facade_reference","reference_area_match"
        if f.index in field: k,role,status=1,"brick_trial_88bb16f","trial"
        if f.index in roles:
            winidx,role=roles[f.index]
            k,status=3,"opening_geometry_job_id"
        records.setdefault(body.name,[]).append(dict(face=f.index,finish_id=k,role=role,status=status,opening=winidx))
        face_ids.append(k)
    assign(body,face_ids,palette)
    for n in sorted(strips):
        o=meshes[n]
        assign(o,[0]*len(o.data.polygons),palette)
        records[n]=[dict(face=f.index, finish_id=0,role="decor_strip",status="finish_unknown") for f in o.data.polygons]
    collection=bpy.data.collections.new("ID review • one existing window exemplar")
    scene.collection.children.link(collection)
    names=[SAMPLE+"_frame",SAMPLE+"_glass"]
    with bpy.data.libraries.load(str(windows_scene),link=False) as (available,loaded):
        if not set(names)<=set(available.objects):raise ValueError("Prototype missing")
        loaded.objects=names
    for o in loaded.objects:
        if o.parent or o.constraints or o.type!="MESH":
            raise ValueError("Expected standalone native sample meshes")
        collection.objects.link(o)
        o.hide_render=False
        o.hide_viewport=False
        if o.name.endswith("_glass"):
            k,role="MainGlass","MainGlass"
            o.name=SAMPLE+"_MainGlass"
        else:
            k,role=9,"frame"
        n=o.name
        bpy.context.view_layer.update()
        geo[n]=fingerprint(o)
        if k == "MainGlass":
            assign(o,[1]*len(o.data.polygons),{1:palette[k]})
        else:
            assign(o,[k]*len(o.data.polygons),palette)
        records[n]=[dict(face=f.index,finish_id=k,role=role,status="proposed") for f in o.data.polygons]
    frame=scene.objects[SAMPLE+"_frame"]
    xyz=world_vertices(frame)
    mid=(xyz.min(0)+xyz.max(0))/2
    basis=np.array([(*proto["tangent_xy"],0.), (*proto["inward_xy"],0.), (0.,0.,1.)])
    local=(xyz-np.array(proto["origin_xyz"])) @ basis.T
    expected=[proto["width_m"],sample["recipe"]["size_m"][1],proto["height_m"]]
    if np.abs(local.min(0)).max()>.0021 or np.abs(local.max(0)-expected).max()>.0021:
        raise ValueError("Prototype bounds and pose differ from the measured source")
    out.mkdir()
    setup(scene)
    scene.display.shading.color_type="MATERIAL"
    scene["agr_review_only"]=True
    scene["agr_unassigned"]=0
    # Preserve a useful material-color view when opening this review file interactively.
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type=="VIEW_3D":
                area.spaces.active.shading.type="SOLID"
                area.spaces.active.shading.color_type="MATERIAL"
    bpy.ops.wm.save_as_mainfile(filepath=str(out/"floor-ID-review.blend"),compress=True)
    scene=load(out/"floor-ID-review.blend")
    if set(scene.objects.keys())!=all_names|{SAMPLE+"_frame",SAMPLE+"_MainGlass"}:
        raise ValueError("Sample insert changed unrelated scene objects")
    counts=Counter()
    for name,faces in records.items():
        o=scene.objects[name]
        if fingerprint(o)!=geo[name]:raise ValueError(f"Changed mesh, UV or placement: {name}")
        attr=o.data.attributes["finish_id"]
        for row,f in zip(faces,o.data.polygons,strict=True):
            k=row["finish_id"]
            if (row["face"]!=f.index or attr.data[f.index].value!=(1 if k=="MainGlass" else k) or
                    o.data.materials[f.material_index].get("agr_finish_id")!=k or (k and f.material_index+1!=(1 if k=="MainGlass" else k))):
                raise ValueError(f"Material ID readback failed: {name} / {f.index}")
            counts[k]+=1
    normal=Vector((*[-x for x in proto["inward_xy"]],0))
    tang=Vector((*proto["tangent_xy"],0))
    target=Vector(mid.tolist())
    camera(scene,target,normal+.48*tang+Vector((0,0,.22)),4.45,out/"detail.png",4.)
    # Second detail shows the three true brick polygons, separate from the window prototype.
    u0,u1,z0,z1=trial["local_field_bounds_m"]
    bnormal=Vector(trial["normal"])
    btangent=Vector(trial["world_tangent"])
    bt=btangent*((u0+u1)/2)+bnormal*trial["plane_depth_m"]+Vector((0,0,(z0+z1)/2))
    camera(scene,bt,bnormal+.25*btangent+Vector((0,0,.17)),6.6,out/"brick-field.png",5.)
    positions=world_vertices(scene.objects["SM_Body_Main"])
    bbox=(positions.max(0)+positions.min(0))/2
    direction=(bnormal+.55*btangent+Vector((0,0,1))).normalized()
    rotation=np.array((-direction).to_track_quat("-Z","Y").to_matrix())
    screen=(positions-bbox)@rotation
    width=2.16*max(abs(screen[:,0]).max(),abs(screen[:,1]).max()*1200/664)
    camera(scene,Vector(bbox.tolist()),direction,float(width),out/"overview.png")
    role_counts = Counter(row["role"] for row in records["SM_Body_Main"])
    manifest=dict(palette=[dict(id=k,label=label,rgb=rgb) for k,(label,rgb) in PALETTE.items()],
                  counts=dict(counts),geometry_unchanged=True,prototype=SAMPLE,prototype_copies=1,
                  body_faces=len(face_ids),body_roles=dict(role_counts),
                  exterior_lattice_faces=len(face_ids)-len(roles),
                  envelope_note="Плоскости внешнего контура включают боковины ниш; их финиш не подтверждён. Отдельная внутренняя обшивка не входит в принятую модель.",
                  openings=apertures,reveal_face_count=len(roles),
                  detail_opening=sample_wins[0],id_authority="jobs/4bk-k3/TASK.md §64–71",reserved_new_parts=[5,6,7,8],brick_faces=sorted(field),per_face=records,
                  reference=reference_report,
                  display_slot_zero="On each mesh, ID 0 uses a special QA display slot, identified by FACE INT finish_id = 0.",
                  unresolved=["Отделка участков без однозначного соответствия источнику, включая стенки ниш",
                              "Финиш откосов по участкам; рабочий ID 3 по заданию К3",
                              "Отделка планок и нижнее примыкание образца"])
    (out/"native.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    run(*(Path(x).resolve() for x in sys.argv[sys.argv.index("--")+1:]))


