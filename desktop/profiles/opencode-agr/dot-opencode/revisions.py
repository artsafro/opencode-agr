"""Operator front end to the Pilot revision commands. No scene logic or agent approvals."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

from dt_ai.core.blender_runner import run_blender
from dt_ai.core.io import file_sha256

PROJECT = Path(__file__).resolve().parents[1]
TOOL = Path(sys.executable).resolve().parents[2] / "tools/blender/twin_revision.py"


def store(path, obj):
    with path.open("x", encoding="utf-8") as out:
        json.dump(obj, out, ensure_ascii=False, indent=2, allow_nan=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id", nargs="?")
    parser.add_argument("--mm", type=float)
    parser.add_argument("--frame")
    parser.add_argument("--apply", metavar="REVIEWED_REPORT_SHA256")
    args = parser.parse_args()
    name = args.id or input("Папка внутри inputs/ (например K3_v002) > ").strip()
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,47}", name) or os.path.isreserved(name):
        raise ValueError("Используйте короткий ID латиницей, цифры, дефис или подчёркивание")
    root = PROJECT / "inputs" / name
    out = PROJECT / "previews"
    for folder in (root, out):
        if not folder.is_dir() or folder.resolve() != folder:
            raise ValueError(f"Нужна обычная папка {folder}")
    os.environ["AGR_INTAKE_ROOT"] = str(PROJECT)
    scene = root / "working.blend"
    snapshot = root / "working.json"
    request = root / "request.json"
    report = out / (name + ".json")
    html = out / (name + ".html")
    dest = root / "merged.blend"

    def pin(path):
        if not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1:
            raise ValueError(f"Проверьте файл {path}")
        return dict(path=path.relative_to(PROJECT).as_posix(), sha256=file_sha256(path))

    def run(*params):
        result = subprocess.run([sys.executable, "-B", "-m", "dt_ai.cli.agr", "twin-review",
                                 spec["path"], "--sha256", spec["sha256"], *params],
                                capture_output=True, encoding="utf-8", env=dict(os.environ, PYTHONUTF8="1"))
        if result.returncode not in (0, 1):
            raise ValueError(result.stdout or result.stderr)
        data = json.loads(result.stdout)
        if data.get("mode") != "revision" or data.get("advisory") is not True:
            raise ValueError("Ожидалось сравнение трёх ревизий")
        return data

    if not args.apply:
        if report.exists() or html.exists():
            raise ValueError("Отчёт уже есть. Для новой сверки используйте новый ID.")
        if not request.exists():
            before, after = pin(root / "base.json"), pin(root / "new.json")
            frame = args.frame or input("Общая система координат в метрах > ").strip()
            mm = args.mm if args.mm is not None else float(input("Допуск в мм > ").replace(",", "."))
            if not frame or not math.isfinite(mm) or mm < 0:
                raise ValueError("Проверьте систему координат и допуск")
            if not snapshot.exists():
                pin(scene)
                run_blender(TOOL, [scene, snapshot], outputs=[snapshot], cwd=root)
            doc = dict(frame=frame, tolerance_mm=mm, reference=dict(file=before),
                       candidate=dict(file=after), working=dict(file=pin(snapshot)))
            options = root / "options.json"
            if options.exists():
                pin(options)
                extra = json.loads(options.read_text(encoding="utf-8-sig"))
                if not isinstance(extra, dict) or extra.keys() - {"parametric", "dependencies", "facade_depth_mm"}:
                    raise ValueError("Проверьте параметры options.json")
                doc.update(extra)
            store(request, doc)
        elif args.frame or args.mm is not None:
            raise ValueError("В готовом request.json уже указаны система координат и допуск")
        spec = pin(request)
        data = run("--out", str(html))
        store(report, data)
        print("OpenCode → agrcore_twin_review", json.dumps(dict(source=spec["path"], sha256=spec["sha256"])))
        print("План", data["counts"], "Нерешённые", data["unresolved"])
        print(html, report, sep="\n")
        print("SHA-256 отчёта для оператора", file_sha256(report))
        print("Сцена не изменена. Проверьте все перемещения, размеры и конфликты.")
        return

    if args.frame or args.mm is not None or not re.fullmatch("[0-9a-f]{64}", args.apply):
        raise ValueError("Для применения нужен SHA-256 проверенного отчёта")
    if pin(report)["sha256"] != args.apply or dest.exists():
        raise ValueError("Проверьте SHA-256 отчёта и отсутствие merged.blend")
    spec = pin(request)
    data = run()
    if data != json.loads(report.read_bytes()) or data.get("scene_sha256") != pin(scene)["sha256"]:
        raise ValueError("Материалы или план изменились. Нужна новая сверка.")
    if not any(data["counts"].get(k) for k in ["translate", "resize"]):
        raise ValueError("Нет допустимых изменений для переноса")
    run_blender(TOOL, [scene, dest, "--report", report, "--sha256", args.apply], outputs=[dest], cwd=root)
    print("Копия проверена ядром", dest, file_sha256(dest))
    print("Осталось на проверке", data["unresolved"])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, EOFError) as exc:
        raise SystemExit(str(exc))

