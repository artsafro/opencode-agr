"""Isolated Blender worker for source-aligned VPM window samples and their native QA."""
import json
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from body_readback import camera, setup


def placement(row):
    u, v = (Vector((*row[k], 0)) for k in ("tangent_xy","inward_xy"))
    if abs(u.length-1) > .0001 or abs(v.length-1) > .0001 or u.cross(v).z < .9999:
        raise ValueError(f"{row['id']}: invalid exterior right/inward axes")
    pose = Matrix((u, v, Vector((0,0,1)))).transposed().to_4x4()
    pose.translation = Vector(row["origin_xyz"])
    return pose


def mat(mid):
    name = f"WindowReview_matid_{mid}"
    item = bpy.data.materials.get(name)
    if item is None:
        item = bpy.data.materials.new(name)
        item["agr_material_id"] = mid
        item.diffuse_color = {1:(.23,.27,.29,1),4:(.20,.24,.26,1),10:(.26,.59,.76,1)}[mid]
    return item


def generated_part(name, data, collection):
    me = bpy.data.meshes.new(name)
    me.from_pydata(data["verts"], [], data["faces"])
    if me.validate():
        raise ValueError("Invalid canonical mesh: " + name)
    me.update()
    slots = sorted(set(data["mat_ids"]))
    for mid in slots:
        me.materials.append(mat(mid))
    for poly, mid in zip(me.polygons, data["mat_ids"]):
        poly.material_index = slots.index(mid)
    obj = bpy.data.objects.new(name, me)
    collection.objects.link(obj)
    return obj


def build(sample):
    r, recipe = sample["measurement"], sample["recipe"]
    key, pose = r["id"], placement(r)
    coll = bpy.data.collections.new("Prototype_" + key)
    bpy.context.scene.collection.children.link(coll)
    if recipe["source"] == "library":
        with bpy.data.libraries.load(recipe["path"], link=False) as (source, dest):
            if set(recipe["objects"]) != set(source.objects):
                raise ValueError("Pinned library variant differs from catalogue")
            dest.objects = list(recipe["objects"])
        for obj in dest.objects:
            part = obj.name.rsplit("_",1)[-1]
            obj.name = key + "_" + part
            coll.objects.link(obj)
            obj.matrix_world = pose @ obj.matrix_world
    else:
        for part, data in recipe["parts"].items():
            obj = generated_part(key+"_"+part, data, coll)
            obj.matrix_world = pose
    for obj in coll.objects:
        obj["source_window"] = r["representative"]
        obj["prototype_type"] = key
        obj["construction"] = recipe["source"]


def inspect(sample):
    r, recipe = sample["measurement"], sample["recipe"]
    key = r["id"]
    frame, glass = (bpy.context.scene.objects[key+"_"+p] for p in ("frame","glass"))
    inv = placement(r).inverted()
    points = [inv @ (frame.matrix_world @ vertex.co) for vertex in frame.data.vertices]
    expected = [r["width_m"],recipe["size_m"][1],r["height_m"]]
    for axis in range(3):
        if abs(min(p[axis] for p in points)) > .0021 or abs(max(p[axis] for p in points)-expected[axis]) > .0021:
            raise ValueError("Saved frame size/pose differs from measurement: "+key)
    if len(glass.data.polygons) != len(r["panes_m"]):
        raise ValueError("Saved glass count differs from source clear lights: "+key)
    frame_tree = BVHTree.FromPolygons(points,[p.vertices[:] for p in frame.data.polygons])
    panes = []
    glass_faces = [[inv @ (glass.matrix_world @ glass.data.vertices[v].co) for v in face.vertices]
                   for face in glass.data.polygons]
    for i,light in enumerate(r["panes_m"]):
        x0,z0,x1,z1 = r["panes_m"][i]
        xmid, zmid = (x0+x1)/2,(z0+z1)/2
        # Catalogue assets may store their polygons in a different order.
        nearest = min(range(len(glass_faces)),key=lambda j:
            (sum(p.x for p in glass_faces[j])/len(glass_faces[j])-xmid)**2+
            (sum(p.z for p in glass_faces[j])/len(glass_faces[j])-zmid)**2)
        vertices = glass_faces.pop(nearest)
        epsilon = .0021
        for x,z,dx,dz in ((x0,zmid,1,0),(x1,zmid,-1,0),(xmid,z0,0,1),(xmid,z1,0,-1)):
            for sign,should_hit in ((1,False),(-1,True)):
                probe = Vector((x+dx*epsilon*sign,-.01,z+dz*epsilon*sign))
                hit = frame_tree.ray_cast(probe,Vector((0,1,0)),expected[1]+.03)[0]
                if (hit is not None) != should_hit:
                    raise ValueError(f"{key} pane {i+1}: saved frame clear-light boundary differs by >2.1 mm")
        cover = [x0-min(p.x for p in vertices), z0-min(p.z for p in vertices),
                 max(p.x for p in vertices)-x1, max(p.z for p in vertices)-z1]
        sash = r.get("sash_outer_m",[None]*len(r["panes_m"]))[i]
        wanted_depth = (r["sash_front_m"][i]+r["sash_depth_m"][i]/2 if sash
                        else recipe["profile"]["depth_m"]/2)
        if any(abs(p.y-wanted_depth) > .0021 for p in vertices):
            raise ValueError(f"{key} pane {i+1}: glass depth {vertices[0].y*1000:.1f} mm, D322 requires {wanted_depth*1000:.1f} mm")
        if min(cover) < -.0021 or max(cover) > .0221:
            raise ValueError("Saved glass differs from source field: "+key)
        panes.append({"field_m":[x0,z0,x1,z1],"cover_m":cover,"glass_plane_m":wanted_depth,
                      "source_glass_extents_m":r.get("glass_depths_m",[None]*len(r["panes_m"]))[i],
                      "sash_outer_m":sash})
    for obj in (frame,glass):
        if any(p.area < 1e-10 or len(p.vertices) != 4 for p in obj.data.polygons):
            raise ValueError("Degenerate or non-quad sample in "+key)
    return {"id":key,"representative":r["representative"],"count_on_floor":r["count"],
            "origin_xyz":r["origin_xyz"],"size_m":expected,"glass_quads":len(glass.data.polygons),
            "frame_quads":len(frame.data.polygons), "front_setback_m":r["front_setback_m"],
            "clearances_m":r["clearances_m"], "construction":recipe["source"],
            "reveal_back_to_frame_m":r.get("reveal_back_to_frame_m"),
            "frame_profile_m":recipe["profile"], "glass_readback":panes,
            "asset":recipe.get("asset"),"fields":recipe["fields"],
            "rejected_assets":recipe.get("rejected_assets",{}),
            "generator_clamped_infill_edges":recipe["clamped_infill_edges"]}


def visible(objects):
    selected = set(objects)
    for ob in bpy.context.scene.objects:
        if ob.type == "MESH":
            ob.hide_render = ob not in selected
            if ob in selected:
                for coll in ob.users_collection:
                    coll.hide_render = False


def preview(sample, out, phase):
    row = sample["measurement"]
    pose = placement(row)
    width, height = row["width_m"], row["height_m"]
    center = pose @ Vector((width/2,0,height/2))
    angle = pose.to_3x3() @ Vector((.12,-1,.075))
    scene = bpy.context.scene
    setup(scene)
    scene.render.resolution_x, scene.render.resolution_y = 906,474
    scene.display.shading.color_type = "MATERIAL"
    zoom = max(width*1.3, height*2.3)
    camera(scene, center, angle, zoom, out/(row["id"]+"-"+phase+".png"), depth=1.5)


def wall_preview_material(walls):
    material = bpy.data.materials.new("Review walls")
    material.diffuse_color = (.67,.70,.71,1)
    for wall in walls:
        wall.data.materials.clear()
        wall.data.materials.append(material)


def source_preview_material(sample, obj):
    # Assign inspection colours on an in-memory copy using measured glass footprints.
    row = sample["measurement"]
    local = placement(row).inverted() @ obj.matrix_world
    obj.data = obj.data.copy()
    obj.data.materials.clear()
    obj.data.materials.append(mat(1))
    obj.data.materials.append(mat(10))
    for poly in obj.data.polygons:
        xyz = [local @ obj.data.vertices[index].co for index in poly.vertices]
        x = sum(p.x for p in xyz) / len(xyz)
        z = sum(p.z for p in xyz) / len(xyz)
        flat = max(p.y for p in xyz)-min(p.y for p in xyz) < .001
        poly.material_index = int(flat and any(a < x < c and b < z < d for a,b,c,d in row["panes_m"]))


def head_section(row, groups):
    """Cut a true vertical section through the first upper sash at its clear-light centre."""
    sashes = row.get("sash_outer_m", [])
    index = next((i for i,sash in enumerate(sashes) if sash), max(range(len(row["panes_m"])),key=lambda i:row["panes_m"][i][3]))
    pane = row["panes_m"][index]
    cut = (pane[0]+pane[2])/2
    high = row["height_m"]
    front = row["front_setback_m"]
    inv = placement(row).inverted()
    result = {}
    for key,objects in groups.items():
        lines = []
        for obj in objects:
            transform = inv @ obj.matrix_world
            bounds = [transform @ Vector(pt) for pt in obj.bound_box]
            if max(p.x for p in bounds)<cut or min(p.x for p in bounds)>cut:
                continue
            if max(p.y for p in bounds)+front < -.04 or min(p.y for p in bounds)+front > front+.16:
                continue
            verts = [transform @ v.co for v in obj.data.vertices]
            for face in obj.data.polygons:
                points = [verts[i] for i in face.vertices]
                hits = []
                for a,b in zip(points,points[1:]+points[:1]):
                    if (a.x <= cut < b.x) or (b.x <= cut < a.x):
                        hit = a.lerp(b,(cut-a.x)/(b.x-a.x))
                        hits.append([round(hit.y+front,5),round(hit.z-high,5)])
                for a,b in zip(hits[::2],hits[1::2]):
                    if a==b or max(a[1],b[1]) < -.24 or min(a[1],b[1]) > .12:
                        continue
                    if max(a[0],b[0]) < -.04 or min(a[0],b[0]) > front+.16:
                        continue
                    lines.append([a,b])
        result[key]=lines
    if not result["wall"] or not result["frame"]:
        raise ValueError("Missing wall or frame at native head section "+row["id"])
    return result


def run(packet):
    out = packet.parent
    req = json.loads(packet.read_text(encoding="utf-8"))
    samples = req["samples"]
    bpy.ops.wm.open_mainfile(filepath=req["body_scene"], load_ui=False)
    scene = bpy.context.scene
    if [o.name for o in scene.objects if o.type=="MESH"] != ["SM_Body_Main"]:
        raise ValueError("Unexpected accepted body mesh inventory")
    for sample in samples:
        build(sample)
    blend = out/"samples.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend), check_existing=False)
    bpy.ops.wm.open_mainfile(filepath=str(blend),load_ui=False)
    scene = bpy.context.scene
    if len([ob for ob in scene.objects if ob.type=="MESH"]) != 1 + 2*len(samples):
        raise ValueError("Saved pilot contains extra or missing sample meshes")
    reports = [inspect(s) for s in samples]
    body = scene.objects["SM_Body_Main"]
    wall_preview_material([body])
    for sample, report in zip(samples,reports):
        key = sample["measurement"]["id"]
        visible([body, scene.objects[key+"_frame"], scene.objects[key+"_glass"]])
        report["sample_head_section"] = head_section(sample["measurement"], {
            "wall":[body],"frame":[scene.objects[key+"_frame"]],"glass":[scene.objects[key+"_glass"]]})
        preview(sample,out,"sample")
    bpy.ops.wm.open_mainfile(filepath=req["source_scene"],load_ui=False)
    scene = bpy.context.scene
    walls = [scene.objects[n] for n in req["wall_names"]]
    if not walls:
        raise ValueError("Missing source walls")
    wall_preview_material(walls)
    for sample, report in zip(samples,reports):
        source = scene.objects[sample["measurement"]["representative"]]
        source_preview_material(sample,source)
        visible(walls+[source])
        report["source_head_section"] = head_section(sample["measurement"],{"wall":walls,"frame":[source]})
        preview(sample,out,"source")
    (out/"native.json").write_text(json.dumps({"blender":bpy.app.version_string,
        "source_walls":len(walls),"samples":reports,"inputs":req["inputs"]},ensure_ascii=False,indent=2),
        encoding="utf-8")


def probe_candidates(packet):
    rejected = {}
    for sample in json.loads(packet.read_text(encoding="utf-8")):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        build(sample)
        bpy.context.view_layer.update()
        try:
            inspect(sample)
        except ValueError as exc:
            rejected[sample["measurement"]["id"]] = {sample["recipe"]["asset"]:str(exc)}
    (packet.parent/"rejected.json").write_text(json.dumps(rejected),encoding="utf-8")


if __name__=="__main__":
    args = sys.argv[sys.argv.index("--")+1:]
    if args[1:]==["--probe"]:
        probe_candidates(Path(args[0]))
    else:
        run(Path(args[0]))
