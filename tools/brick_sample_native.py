"""Local K3 finish witness on an existing saved wall mesh, in world metres."""
import json
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decor_build_native import load, mesh_digest, snapshot, world_vertices
from body_readback import camera

TOL = 0.0006
TILE = (0.280, 0.085)
JOINT = 0.010


def footprint(geom, wall, normal):
    idx, = np.flatnonzero(geom["names"] == wall)
    tris = geom["triangles"][geom["objects"] == idx]
    tangent = np.array([-normal[1], normal[0], 0.])
    depths = tris @ normal
    front = depths.max()
    face = tris[np.max(abs(depths-front),axis=1)<TOL]
    # This witness only supports a single planar rectangle, verified by its
    # actual boundary and triangle area. Other source shapes need their own mask.
    if len(face) != 2:
        raise ValueError("Selected source surface is not a triangulated rectangle")
    us, zs = face @ tangent, face[:,:,2]
    rect = np.array([us.min(),us.max(),zs.min(),zs.max()])
    corners = {tuple(v) for v in np.round(np.column_stack([us.ravel(),zs.ravel()]),5)}
    expected = {(round(float(u),5),round(float(z),5)) for u in rect[:2] for z in rect[2:]}
    area = sum(np.linalg.norm(np.cross(t[1]-t[0],t[2]-t[0]))/2 for t in face)
    if len(corners)!=4 or corners!=expected or not np.isclose(area,np.ptp(us)*np.ptp(zs),atol=.00001):
        raise ValueError("Source rectangle boundary/area mismatch")
    return tangent, float(front), rect


def candidate_polys(body,normal,tangent,front,rect):
    xyz=world_vertices(body)
    ids=[]
    for f in body.data.polygons:
        q=xyz[list(f.vertices)]
        fn=body.matrix_world.to_3x3().inverted().transposed() @ f.normal
        if np.dot(fn.normalized(),normal)<.999 or abs(q@normal-front).max()>TOL:
            continue
        u,z=q@tangent,q[:,2]
        if min(rect[1],u.max())-max(rect[0],u.min())>TOL and min(rect[3],z.max())-max(rect[2],z.min())>TOL:
            ids.append(f.index)
    if not ids:
        raise ValueError("No accepted body exterior polygon overlaps the measured source field")
    return ids


def srgb(byte):
    c=byte/255.
    return c/12.92 if c<=.04045 else ((c+.055)/1.055)**2.4


def trial_material(original,tangent,rect,rgb):
    mat=original.copy() if original else bpy.data.materials.new("Brick trial")
    mat.name="K3_88bb16f · плитка 280×85 · проба"
    mat.use_nodes=True
    tree=mat.node_tree
    def connect(value,sock):
        if isinstance(value,bpy.types.NodeSocket):
            tree.links.new(value,sock)
        else:
            sock.default_value=value
    def math_node(op,a,b=0):
        n=tree.nodes.new("ShaderNodeMath")
        n.operation=op
        connect(a,n.inputs[0]); connect(b,n.inputs[1])
        return n.outputs[0]
    out=tree.get_output_node("ALL")
    if out is None:
        out=next((n for n in tree.nodes if n.type=="OUTPUT_MATERIAL" and n.is_active_output),None)
    if out is None:
        raise ValueError("Missing original material output")
    old=out.inputs["Surface"].links
    if not old:
        raise ValueError("Unsupported empty surface shader")
    old_shader=old[0].from_socket
    pos=tree.nodes.new("ShaderNodeNewGeometry").outputs["Position"]
    uv=tree.nodes.new("ShaderNodeVectorMath"); uv.operation="DOT_PRODUCT"
    connect(pos,uv.inputs[0]); uv.inputs[1].default_value=tuple(tangent)
    u=math_node("SUBTRACT",uv.outputs["Value"],float(rect[0]))
    split=tree.nodes.new("ShaderNodeSeparateXYZ"); connect(pos,split.inputs[0])
    z=math_node("SUBTRACT",split.outputs["Z"],float(rect[2]))
    # Face + joint is the course module. Half-bond phase alternates by course.
    height=TILE[1]+JOINT
    width=TILE[0]+JOINT
    course=math_node("FLOOR",math_node("DIVIDE",z,height))
    offset=math_node("MULTIPLY",math_node("MODULO",course,2),width/2)
    local_u=math_node("FLOORED_MODULO",math_node("ADD",u,offset),width)
    local_z=math_node("FLOORED_MODULO",z,height)
    tile=math_node("MULTIPLY",math_node("LESS_THAN",local_u,TILE[0]),math_node("LESS_THAN",local_z,TILE[1]))
    mixcolor=tree.nodes.new("ShaderNodeMixRGB")
    connect(tile,mixcolor.inputs[0])
    mixcolor.inputs[1].default_value=(.12,.10,.095,1.)
    mixcolor.inputs[2].default_value=(*[srgb(b) for b in rgb],1.)
    finish=tree.nodes.new("ShaderNodeBsdfPrincipled")
    finish.inputs["Roughness"].default_value=.83
    connect(mixcolor.outputs[0],finish.inputs["Base Color"])
    in_u=math_node("MULTIPLY",math_node("GREATER_THAN",u,0),math_node("LESS_THAN",u,float(rect[1]-rect[0])))
    in_z=math_node("MULTIPLY",math_node("GREATER_THAN",z,0),math_node("LESS_THAN",z,float(rect[3]-rect[2])))
    mask=math_node("MULTIPLY",in_u,in_z)
    mask.node.label="Только наружное поле исходной стены 88bb16f"
    mux=tree.nodes.new("ShaderNodeMixShader")
    connect(mask,mux.inputs[0]);connect(old_shader,mux.inputs[1]); connect(finish.outputs[0],mux.inputs[2])
    connect(mux.outputs[0],out.inputs["Surface"])
    return mat


def review(scene,out,center,normal,tangent,width):
    scene.render.engine="CYCLES"
    scene.cycles.device="CPU"
    scene.cycles.samples=12
    scene.cycles.seed=19
    scene.cycles.use_denoising=True
    scene.render.threads_mode="FIXED"; scene.render.threads=3
    scene.render.resolution_x=920; scene.render.resolution_y=820
    scene.render.resolution_percentage=100
    scene.render.image_settings.file_format="PNG"
    scene.render.film_transparent=False
    scene.view_settings.view_transform="Standard"
    scene.view_settings.look="None"
    for o in scene.objects:
        if o.type=="LIGHT": o.hide_render=True
    world=bpy.data.worlds.new("Neutral preview")
    world.use_nodes=True
    world.node_tree.nodes["Background"].inputs["Color"].default_value=(.82,.82,.82,1)
    world.node_tree.nodes["Background"].inputs["Strength"].default_value=.65
    scene.world=world
    lamp=bpy.data.lights.new("Preview sun","SUN")
    lamp.energy=2.2; lamp.angle=.14
    sun=bpy.data.objects.new("Preview sun",lamp);scene.collection.objects.link(sun)
    light=normal+.4*tangent+Vector((0,0,.95))
    sun.rotation_euler=(-light).to_track_quat("-Z","Y").to_euler()
    camera(scene,center,normal+.12*tangent+Vector((0,0,.04)),width,out,4.)


def run(base,geompath,packet,out):
    req=json.loads(packet.read_bytes())
    wall,strip=req["wall"],req["strip"]
    if not wall.endswith("88bb16f") or not strip.endswith("1ccfb7f") or out.exists():
        raise ValueError("Expected chosen K3 trial and a fresh output directory")
    rgb=req["color_srgb"]
    if len(rgb)!=3 or not all(type(c)==int and 0<=c<=255 for c in rgb):
        raise ValueError("Swatch must be sRGB bytes")
    normal=np.array([*req["normal_xy"],0.],dtype=float)
    if abs(np.linalg.norm(normal)-1)>.0001:
        raise ValueError("Invalid source normal")
    with np.load(geompath) as geom:
        tangent,front,rect=footprint(geom,wall,normal)
    scene=load(base)
    body=scene.objects["SM_Body_Main"]
    before=snapshot(scene)
    detail=world_vertices(scene.objects[strip])
    if not rect[0] <= (detail@tangent).mean() <= rect[1]:
        raise ValueError("Source wall field does not line up with the reviewed strip")
    center=Vector(normal*front+tangent*rect[:2].mean()+np.array([0.,0.,rect[2:].mean()]))
    width=max(3.,float(rect[3]-rect[2])*1.18)
    out.mkdir()
    nvec,tvec=Vector(normal),Vector(tangent)
    review(scene,out/"before.png",center,nvec,tvec,width)
    scene=load(base)
    body=scene.objects["SM_Body_Main"]
    ids=candidate_polys(body,normal,tangent,front,rect)
    slots=list(body.data.materials)
    original_indices=[f.material_index for f in body.data.polygons]
    if not slots:
        body.data.materials.append(None)
    per_slot={}
    for idx in ids:
        f=body.data.polygons[idx]
        old=f.material_index
        if old not in per_slot:
            old_mat=slots[old] if old<len(slots) else None
            mat=trial_material(old_mat,tangent,rect,rgb)
            body.data.materials.append(mat)
            per_slot[old]=len(body.data.materials)-1
        f.material_index=per_slot[old]
    bpy.ops.wm.save_as_mainfile(filepath=str(out/"floor.blend"),compress=True)
    scene=load(out/"floor.blend")
    body=scene.objects["SM_Body_Main"]
    now=snapshot(scene)
    if set(now)!=set(before) or any(now[n]!=before[n] for n in before if n!=body.name):
        raise ValueError("Other scene objects changed")
    changed={f.index for f in body.data.polygons if f.material_index!=original_indices[f.index]}
    if changed!=set(ids):
        raise ValueError("Reopened material assignment mismatch")
    review(scene,out/"after.png",center,nvec,tvec,width)
    # Undo only material assignment in memory for independent geometry/slot check.
    for f,i in zip(body.data.polygons,original_indices): f.material_index=i
    while len(body.data.materials)>len(slots):
        body.data.materials.pop(index=len(body.data.materials)-1)
    if mesh_digest(body)!=before[body.name][-1] or now[body.name][:3]!=before[body.name][:3]:
        raise ValueError("Body mesh or transforms changed")
    report=dict(wall=wall,strip=strip,brick_mm=[280,85],joint_mm=10,bond="running half bond, trial",swatch_srgb=rgb,
                swatch_reference=req["swatch_reference"],geometry_unchanged=True,untouched_objects=len(before)-1,
                wall_polygons=len(body.data.polygons),selected_polygons=len(ids),selected_indices=ids,
                plane_depth_m=front,local_field_bounds_m=rect.tolist(),normal=normal.tolist(),world_tangent=tangent.tolist(),
                mask="world position rectangle of the measured two exterior source triangles, restricted to coplanar outward body faces")
    (out/"native.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    run(*(Path(p).resolve() for p in sys.argv[sys.argv.index("--")+1:]))
