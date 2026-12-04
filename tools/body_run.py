"""Run the canonical AGR lattice builder and review its saved one-floor pilot."""
import hashlib
import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def _read(path):
    return path.read_text(encoding="utf-8-sig")


def _run(args):
    result = subprocess.run([str(value) for value in args], stdin=subprocess.DEVNULL,
                            capture_output=True, encoding="utf-8", errors="replace",
                            timeout=720, env={**os.environ, "PYTHONUTF8": "1"})
    if result.returncode:
        raise ValueError((result.stdout + result.stderr)[-4000:])


def _review_sheet(out, report):
    sheet = Image.new("RGB", (1600, 1070), "#f0f4f4")
    draw = ImageDraw.Draw(sheet)
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    title = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 31)
    heading = ImageFont.truetype(str(fonts / "segoeuib.ttf"), 22)
    label = ImageFont.truetype(str(fonts / "segoeui.ttf"), 19)
    draw.text((25, 13), "Стены типового этажа с проёмами", font=title, fill="#142b34")
    draw.text((25, 60), f"Отметки {report['z_min_m']:+.3f} … {report['z_max_m']:+.3f} м"
              f"     ·     {report['openings']} проёмов     ·     {report['quads']} квадов",
              font=label, fill="#3a5661")
    for pos, name, caption in [
        ((24, 102), "overview", "Стены, построенные решёткой"),
        ((24, 587), "source_detail", "Выбранный проём в исходных стенах"),
        ((810, 587), "detail", "Тот же проём в новой сетке"),
    ]:
        x, y = pos
        draw.text((x, y), caption, font=heading, fill="#142b34")
        with Image.open(out / f"{name}.png") as frame:
            sheet.paste(frame.convert("RGB").resize((766, 424), Image.Resampling.LANCZOS), (x, y + 35))

    x0, y0, w, h = 810, 137, 766, 424
    draw.text((x0, y0 - 35), f"Сечение на отметке {report['section_z_m']:+.3f} м",
              font=heading, fill="#142b34")
    draw.rectangle((x0, y0, x0 + w, y0 + h), fill="white")
    sections = report["sections_xy_m"]
    points = [p for lines in sections.values() for edge in lines for p in edge]
    xmin, ymin = map(min, zip(*points))
    xmax, ymax = map(max, zip(*points))
    k = min((w - 42) / max(0.01, xmax - xmin), (h - 64) / max(0.01, ymax - ymin))
    def pixel(p):
        return (x0 + w / 2 + (p[0] - (xmax + xmin) / 2) * k,
                y0 + (h - 30) / 2 - (p[1] - (ymax + ymin) / 2) * k)
    for key, colour, thickness in [("source", "#8d9297", 4), ("body", "#057f87", 2)]:
        for a, b in sections[key]:
            draw.line([pixel(a), pixel(b)], fill=colour, width=thickness)
    dx, dy = pixel(report["detail_xy_m"])
    draw.ellipse([dx - 7, dy - 7, dx + 7, dy + 7], outline="#bb5618", width=3)
    draw.text((x0 + 12, y0 + h - 29), "Серый — исходные стены   ·   Бирюзовый — тело   ·   Круг — крупный вид",
              font=label, fill="#324d57")
    sheet.save(out / "review.png")


def run_body(*, agr, blender, plan, evidence, source_scene, wall_names, out, detail_xy=None):
    """All paths and exact wall names come from the job adapter, never from a command string."""
    plan, evidence, source_scene, out = map(Path, (plan, evidence, source_scene, out))
    data, measured = json.loads(_read(plan)), json.loads(_read(evidence))
    plan_sha = hashlib.sha256(plan.read_bytes()).hexdigest()
    if measured.get("plan_sha256") != plan_sha:
        raise ValueError("Opening measurement evidence is missing or belongs to a different BodyPlan")
    if data.get("floors") != 1:
        raise ValueError("This pilot is for one floor")
    windows = data.get("windows", [])
    rows = measured.get("openings", [])
    if not windows or len(windows) != len(rows):
        raise ValueError("Every proposed opening requires a measured source opening")
    levels = data["loops"] + [data["step"]]
    def window_key(row):
        return int(row["ring"]), float(row["s0"]), float(row["s1"])
    if len({row["window"] for row in rows}) != len(rows):
        raise ValueError("Opening measurements contain duplicate window references")
    ordered_rows = sorted(rows, key=window_key)
    for w, row in zip(sorted(windows, key=lambda w: tuple(w[:3])), ordered_rows):
        if len(w) != 6 or w[5] <= 0:
            raise ValueError("Expected a measured open reveal at every window")
        proposed = [*w[:3], data["z0"] + levels[w[3]], data["z0"] + levels[w[4]], w[5]]
        measured_bounds = [*window_key(row), row["bottom_m"], row["top_m"], row["reveal_m"]]
        if not all(math.isclose(a, b, rel_tol=0, abs_tol=1e-5) for a, b in zip(proposed, measured_bounds)):
            raise ValueError(f"Source measurements disagree with BodyPlan for {row['window']}")
    if not wall_names or len(wall_names) != len(set(wall_names)):
        raise ValueError("Source review needs unique approved wall names")
    if out.exists():
        raise ValueError("Use a new directory for the wall model")
    _run([agr, "body", "--blender", blender, plan.resolve(), out.resolve()])
    build = json.loads(_read(out / "build.json"))
    if build.get("openings") != len(windows) or build["body"]["floors"] != 1:
        raise ValueError("Canonical body builder did not retain the measured opening count or floor scope")
    packet = {"source_scene": str(source_scene.resolve()), "wall_names": wall_names, "plan": data,
              "detail_xy": detail_xy}
    with tempfile.TemporaryDirectory(dir=out) as temporary:
        request = Path(temporary) / "readback-request.json"
        request.write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
        _run([blender, "-b", "--factory-startup", "--disable-autoexec", "--offline-mode", "-t", "2",
              out / "body.blend", "--python-exit-code", "2", "--python",
              Path(__file__).with_name("body_readback.py"), "--", request, out])
    report = json.loads(_read(out / "native_readback.json"))
    _review_sheet(out, report)
    if report["body_failed_probes"] or report["source_failed_probes"]:
        raise ValueError(f"Source/constructed opening comparison needs correction; inspect "
                         f"{out / 'native_readback.json'} and {out / 'review.png'}")
    return {"status": "awaiting_visual_review", "scene": str(out / "body.blend"),
            "image": str(out / "review.png"), "readback": str(out / "native_readback.json"),
            "plan_sha256": plan_sha, "openings": len(windows), "quads": report["quads"]}
