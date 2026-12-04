"""Conservative surface matches from a registered K3 reference floor to full vertical quads."""
import json
from collections import Counter
from pathlib import Path

import bpy
import numpy as np


def vertices(obj):
    xyz = np.asarray([list(v.co) for v in obj.data.vertices])
    matrix = np.asarray(obj.matrix_world)
    return xyz @ matrix[:3, :3].T + matrix[:3, 3]


def registration(glass_xy, inventory):
    rows = inventory["instances"]
    widths = {r["id"]: r["width_m"] for r in inventory["types"]}
    current = np.asarray([
        np.asarray(row["origin_xyz"][:2]) + np.asarray(row["tangent_xy"]) * widths[row["type_id"]] / 2
        + np.asarray(row["inward_xy"]) * .05 for row in rows
    ])
    if glass_xy.shape != (33, 2) or current.shape != glass_xy.shape:
        raise ValueError("Reference and current floors require the complete 33-opening witness")
    a, b = glass_xy-glass_xy.mean(0), current-current.mean(0)
    best = None
    for ang in np.linspace(0, 2*np.pi, 720, endpoint=False):
        rot = np.array([[np.cos(ang), -np.sin(ang)], [np.sin(ang), np.cos(ang)]])
        dist = np.linalg.norm((a@rot)[:, None, :]-b[None, :, :], axis=2)
        order = dist.argmin(1)
        if len(set(order)) != len(order):
            continue
        err = np.sum(dist[np.arange(len(a)), order]**2)
        if best is None or err < best[0]:
            best = (err, order)
    if best is None:
        raise ValueError("No bijective reference window registration")
    order = best[1]
    u, _, vh = np.linalg.svd(a.T@b[order])
    rot = u@vh
    shift = current.mean(0)-glass_xy.mean(0)@rot
    residual = np.linalg.norm(a@rot-b[order], axis=1)
    if np.linalg.det(rot) < .999 or np.median(residual) > .06 or residual.max() > .35:
        raise ValueError("Reference floor window registration incompatible")
    return rot, shift, residual


def plane_data(tris):
    av = np.cross(tris[:,1]-tris[:,0], tris[:,2]-tris[:,0])
    lengths = np.linalg.norm(av,axis=1)
    normals = av/np.maximum(lengths, 1e-12)[:,None]
    return normals, lengths/2, tris.mean(1)


def tighten(src, dst):
    # Independently constrain the glass-derived in-plane pose by the continuous
    # exterior field of each of the three long facade directions of K3.
    anchors = []
    for angle in (90., -20., -160.):
        n = np.array([np.cos(np.deg2rad(angle)), np.sin(np.deg2rad(angle)), 0.])
        offsets = []
        for tris in (src, dst):
            norms, areas, centers = plane_data(tris)
            keep = ((norms@n)>np.cos(np.deg2rad(.07))) & (areas>.01)
            if not np.any(keep):
                raise ValueError("Missing facade orientation in registration")
            depths = centers[keep]@n
            # Dominant continuous coplanar cluster, within 10 mm of its seed.
            hits = np.abs(depths[:,None]-depths[None,:]) < .010
            i = np.argmax(hits @ areas[keep])
            mask = hits[i]
            if areas[keep][mask].sum() < 4:
                raise ValueError("Insufficient facade registration area")
            offsets.append(float(np.average(depths[mask], weights=areas[keep][mask])))
        anchors.append((n[:2], offsets[1]-offsets[0]))
    axes = np.array([r[0] for r in anchors])
    gaps = np.array([r[1] for r in anchors])
    shift = np.linalg.lstsq(axes,gaps,rcond=None)[0]
    if np.linalg.norm(shift)>.05 or np.abs(axes@shift-gaps).max()>.006:
        raise ValueError("The independent facade anchors disagree")
    return shift, gaps.tolist()


def clip_area(poly, bounds):
    """Area of a projected source triangle clipped to an axis-aligned vertical quad."""
    for axis, limit, sign in ((0,bounds[0],1),(0,bounds[1],-1),(1,bounds[2],1),(1,bounds[3],-1)):
        if len(poly)<3:
            return 0.
        clipped=[]
        prev=poly[-1]
        for curr in poly:
            a,b=(prev[axis]-limit)*sign,(curr[axis]-limit)*sign
            if (a>=0)!=(b>=0):
                clipped.append(prev+(curr-prev)*a/(a-b))
            if b>=0:
                clipped.append(curr)
            prev=curr
        poly=clipped
    if len(poly)<3:
        return 0.
    p=np.asarray(poly)
    return abs(float(p[:,0]@np.roll(p[:,1],-1)-p[:,1]@np.roll(p[:,0],-1)))/2


def match(body, etalon_path, inventory_path):
    etalon_path=Path(etalon_path).resolve(strict=True)
    inventory=json.loads(Path(inventory_path).read_bytes())
    if any(Path(bpy.path.abspath(lib.filepath)).resolve()==etalon_path for lib in bpy.data.libraries):
        raise ValueError("Reference should not already be linked into review scene")
    with bpy.data.libraries.load(str(etalon_path),link=True) as (_,parts):
        parts.objects=["K3_TypFloor","K3_TypGlass"]
    reference, glass=parts.objects
    lib=reference.library
    try:
        if [s.name for s in reference.material_slots][:2] != ["ID1_Brick","ID2_AKP_RAL4009"]:
            raise ValueError("Unknown source facade IDs")
        xyz=vertices(reference)
        reference.data.calc_loop_triangles()
        faces=reference.data.polygons
        src=np.asarray([xyz[list(t.vertices)] for t in reference.data.loop_triangles])
        ids=np.asarray([1+faces[t.polygon_index].material_index for t in reference.data.loop_triangles])
        g=vertices(glass)
        centers=np.asarray([g[list(f.vertices)].mean(0)[:2] for f in glass.data.polygons])
    finally:
        bpy.data.libraries.remove(lib)
    rot,shift,residual=registration(centers,inventory)
    dstxyz=vertices(body)
    body.data.calc_loop_triangles()
    dst=np.asarray([dstxyz[list(t.vertices)] for t in body.data.loop_triangles])
    dz=dstxyz[:,2].min()-xyz[:,2].min()
    if abs(np.ptp(xyz[:,2])-np.ptp(dstxyz[:,2]))>.002:
        raise ValueError("Floor heights differ")
    src[:,:,:2]=src[:,:,:2]@rot+shift
    src[:,:,2]+=dz
    adjust,anchors=tighten(src[np.isin(ids,[1,2])],dst)
    src[:,:,:2]+=adjust
    normals,_,_=plane_data(src)
    found={}
    for f in body.data.polygons:
        q=dstxyz[list(f.vertices)]
        if len(q)!=4:
            continue
        n=np.cross(q[1]-q[0],q[2]-q[0]); n/=max(np.linalg.norm(n),1.e-15)
        if abs(n[2])>.001:
            continue
        t=np.array([-n[1],n[0],0]); u=q@t; z=q[:,2]
        bounds=(u.min(),u.max(),z.min(),z.max())
        area=np.ptp(u)*np.ptp(z)
        if area<1.e-4 or np.max(np.minimum(abs(z-z.min()),abs(z-z.max())))>.0001 or np.max(np.minimum(abs(u-u.min()),abs(u-u.max())))>.0001:
            continue
        # Match normal, all three vertex distances, z and lateral bounds.
        us=src@t
        mask=((normals@n)>.99998)&(np.max(abs(src@n-q[0]@n),axis=1)<.006)
        mask&=(src[:,:,2].max(1)>bounds[2])&(src[:,:,2].min(1)<bounds[3])&(us.max(1)>bounds[0])&(us.min(1)<bounds[1])
        covered=Counter()
        polygons=[]
        for k in np.flatnonzero(mask):
            sq=np.column_stack((us[k],src[k,:,2]))
            covered[int(ids[k])]+=clip_area(sq,bounds)
            polygons.append((int(ids[k]),sq))
        if not covered:continue
        mid,max_area=covered.most_common(1)[0]
        if mid not in (1,2) or abs(max_area/area-1)>=.001 or (sum(covered.values())-max_area)/area>=.0001:
            continue
        # Additional spatial witnesses prevent a hole being counterbalanced by
        # duplicate geometry elsewhere in the summed projected intersections.
        witnessed=True
        for fu in (.02,.24,.51,.76,.98):
            for fz in (.02,.26,.49,.74,.98):
                point=np.array([bounds[0]+fu*(bounds[1]-bounds[0]),bounds[2]+fz*(bounds[3]-bounds[2])])
                materials=set()
                for material,tri in polygons:
                    edge=np.roll(tri,-1,axis=0)-tri
                    offset=point-tri
                    signs=edge[:,0]*offset[:,1]-edge[:,1]*offset[:,0]
                    if np.min(signs)>=-1e-9 or np.max(signs)<=1e-9:
                        materials.add(material)
                if materials!={mid}:
                    witnessed=False
                    break
            if not witnessed:
                break
        if witnessed:
            found[f.index]=mid
    return found,dict(source=str(etalon_path),rotation=rot.tolist(),translation_xy=(shift+adjust).tolist(),
                      translation_z=float(dz),registered_openings=33,window_residual_max_m=float(residual.max()),
                      window_residual_median_m=float(np.median(residual)),facade_anchor_deltas_m=anchors,
                      plane_tolerance_m=.006,min_face_coverage=.999,interior_witnesses_per_face=25,
                      reference_matches=dict(Counter(found.values())))
