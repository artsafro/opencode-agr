"""Render a pre-modelling review sheet from selected triangles of an immutable FBX."""
import json
import sys
from pathlib import Path

import numpy as np


def extract(packet, work):
    import bpy

    bpy.ops.wm.read_factory_settings(use_empty=True)
    result = bpy.ops.import_scene.fbx(filepath=packet["source"], use_image_search=False)
    if "FINISHED" not in result:
        raise ValueError("FBX import failed")
    meshes, labels = [], []
    for index, group in enumerate(packet["groups"]):
        for name in group["names"]:
            obj = bpy.data.objects.get(name)
            if not obj or obj.type != "MESH":
                raise ValueError(f"Source mesh missing: {name}")
            mesh = obj.data
            mesh.calc_loop_triangles()
            indices = np.empty(3 * len(mesh.loop_triangles), dtype=np.int32)
            mesh.loop_triangles.foreach_get("vertices", indices)
            if not len(indices):
                raise ValueError(f"Empty source mesh: {name}")
            vertices = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", vertices)
            world = np.array(obj.matrix_world)
            points = vertices.reshape(-1, 3) @ world[:3, :3].T + world[:3, 3]
            meshes.append(points[indices].reshape(-1, 3, 3))
            labels.append(np.full(len(indices) // 3, index))
    np.savez(work / "geometry.npz", triangles=np.concatenate(meshes), labels=np.concatenate(labels))


def render(packet, work):
    import colorsys
    import textwrap
    from PIL import Image, ImageDraw, ImageFont

    geo = np.load(work / "geometry.npz")
    triangles, labels = geo["triangles"], geo["labels"]
    font_dir = Path("C:/Windows/Fonts")
    def font(size, bold=False):
        return ImageFont.truetype(str(font_dir / ("segoeuib.ttf" if bold else "segoeui.ttf")), size)

    groups = packet["groups"]
    palette = [(35, 112, 165), (225, 112, 34), (29, 153, 123), (161, 88, 176)]
    for i in range(len(palette), len(groups)):
        palette.append(tuple(int(c * 255) for c in colorsys.hsv_to_rgb((i * 0.618) % 1, .65, .76)))
    legend = []
    for group in groups:
        title = f"{group['part']}   ·   {len(group['names'])} об."
        description = group["note"] or ("Выделено в исходном FBX" if group["names"] else "Нет выделенной геометрии")
        legend.append((title, textwrap.wrap(description, width=42)))
    height = max(780, 174 + sum(65 + 23 * len(lines) for _, lines in legend))
    image = Image.new("RGB", (1500, height), "#f5f6f6")
    draw = ImageDraw.Draw(image)
    ink, gray = "#172a34", "#435660"
    draw.text((38, 22), "Парт-лист  /  визуальное согласование", fill=ink, font=font(34, True))
    draw.text((40, 76), packet["job"] + "    ·    " + Path(packet["source"]).name, fill=gray, font=font(19))
    def view(box, horizontal, vertical, title):
        left, top, right, bottom = box
        draw.rounded_rectangle(box, radius=12, fill="white")
        draw.text((left + 20, top + 10), title, fill=ink, font=font(20, True))
        h, v = np.asarray(horizontal, float), np.asarray(vertical, float)
        h /= np.linalg.norm(h)
        v /= np.linalg.norm(v)
        normal = np.cross(h, v)
        projected = np.stack((triangles @ h, -(triangles @ v)), axis=2)
        low, high = projected.min(axis=(0, 1)), projected.max(axis=(0, 1))
        scale = min((right-left-60) / max(high[0]-low[0], 1e-9),
                    (bottom-top-70) / max(high[1]-low[1], 1e-9))
        pixels = ((projected - (low+high)/2) * scale + [(left+right)/2, (top+bottom+31)/2]).round().astype(int)
        depths = (triangles @ normal).mean(axis=1)
        face_normals = np.cross(triangles[:,1]-triangles[:,0], triangles[:,2]-triangles[:,0])
        norms = np.maximum(np.linalg.norm(face_normals, axis=1), 1e-12)
        light = .72 + .28 * np.abs(face_normals @ np.array([.36, -.48, .8]) / norms)
        shades = (np.asarray(palette)[labels] * light[:,None]).astype(int)
        for t in np.argsort(depths, kind="stable"):
            draw.polygon([tuple(p) for p in pixels[t].tolist()], fill=tuple(shades[t].tolist()))

    view((36,125,997,466), [1,1,0], [-.35,.35,1], "Аксонометрия  /  исходные меши")
    view((36,480,997,716), [1,0,0], [0,1,0], "План  /  вид сверху")
    draw.rounded_rectangle((1012,125,1465,height-64), radius=12, fill="white")
    y = 143
    for i, (title, lines) in enumerate(legend):
        assigned = bool(groups[i]["names"])
        draw.rounded_rectangle((1032,y+4,1052,y+24), radius=4, fill=palette[i] if assigned else "white", outline=gray)
        draw.text((1062,y), title, fill=ink, font=font(20, True))
        y += 32
        for line in lines:
            draw.text((1032,y),line, fill=gray,font=font(17))
            y += 23
        y += 33
    draw.text((40,height-48), "Gate 1   ·   версия " + packet["digest"][:16] + "   ·   FBX " +
              packet["source_sha256"][:16] + "   ·   геометрия источника до моделирования", fill=gray,font=font(18))
    image.save(work / "parts.png")


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    action, directory = args
    folder = Path(directory)
    packet = json.loads((folder / "selection.json").read_text(encoding="utf-8"))
    {"extract": extract, "render": render}[action](packet, folder)
