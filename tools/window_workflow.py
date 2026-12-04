"""Connect the accepted wall version, source evidence and one-per-type window review."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from body_run import _run
from wall_workflow import wall_inputs


def revise_sample(folder, card, sample, remark, workspace, blender, sha):
    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    task = read(folder / "window-task.json")
    previous = card.get("window_workflow", {})
    if task["proposal"] != card["digest"] or previous.get("status") != "awaiting_window_sample_review":
        raise ValueError("Job has no pending window samples on the accepted wall proposal")
    if not remark.strip() or len(remark) > 2000:
        raise ValueError("Supply a short window revision remark")
    if not task.get("revision_parent") or not task.get("revision_parent_sha256"):
        raise ValueError("This job needs a verified AGR window-samples parent version")
    runs = (folder / "window-runs").resolve(strict=True)
    parent = (workspace / task["revision_parent"]).resolve(strict=True)
    if not runs.is_relative_to(folder) or not parent.is_relative_to(runs):
        raise ValueError("Registered parent must be inside this job's window-runs")
    parent_hash = sha(parent / "decision.json")
    if parent_hash != task["revision_parent_sha256"]:
        raise ValueError("Registered parent has changed")
    record = read(parent / "decision.json")
    for field, key in (("body", "scene"), ("source", "working_scene")):
        if record["inputs"].get(record[field]) != task["hashes"][key]:
            raise ValueError(f"Parent {field} differs from the accepted scene")
    inventory = (workspace / previous["inventory"]).resolve(strict=True)
    if not inventory.is_relative_to(runs) or sha(inventory) != previous["files"][previous["inventory"]]:
        raise ValueError("Window inventory changed")
    target = next((r for r in read(inventory)["types"] if r["id"] == sample), None)
    row = next((s["row"] for s in record["samples"] if s["id"] == sample), None)
    if not target or not row or any(target[key] != row[key] for key in
                                    ("representative", "origin_xyz", "tangent_xy", "inward_xy", "width_m", "height_m")):
        raise ValueError("Select a window sample from the registered floor review")
    repo = Path(os.environ.get("AGR_WINDOW_REVISE_ROOT", "C:/Users/artsafro/.AGR-pilot-live")).resolve(strict=True)
    cli = repo / "src/dt_ai/cli/agr.py"
    sources = [cli, repo / "tools/windows/samples.py", repo / "tools/windows/samples_blender.py",
               repo / "tools/windows/samples_sheet.py"]
    signature = [parent_hash, sample, remark, [sha(path) for path in sources]]
    fingerprint = hashlib.sha256(json.dumps(signature, ensure_ascii=False).encode()).hexdigest()
    out = runs / ("revise-" + fingerprint[:24])
    if not out.exists():
        cmd = [sys.executable, "-B", str(cli), "window-samples", "revise", record["job"],
               "--sample", sample, "--remark", remark, "--from-version", str(parent),
               "--blender", str(blender), "--out", str(out)]
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(repo / "src")}
        proc = subprocess.run(cmd, cwd=repo, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=900)
        if proc.returncode:
            raise ValueError("AGR window revision: " + (proc.stderr or proc.stdout)[-4000:])
    result = read(out / "decision.json")
    revision = result["revision"]
    if (revision["parent_sha256"], revision["sample"], revision["remark"], result["repetition"]) != (
            parent_hash, sample, remark, False):
        raise ValueError("Revision differs from requested scope")
    if sorted(s["id"] for s in result["samples"]) != sorted(s["id"] for s in record["samples"]):
        raise ValueError("Revision changed the reviewed set of windows")

    def artifact(name):
        path = (out / name).resolve(strict=True)
        if path.parent != out or sha(path) != result["artifacts"][name]:
            raise ValueError("Revision evidence changed")
        return path.relative_to(workspace).as_posix()

    pages = [artifact(name) for name in result["images"] if name.lower().endswith(".png")]
    if not pages:
        raise ValueError("AGR returned no comparison PNG")
    measured = revision["result"]
    return {"sample": sample, "status": measured["status"], "scene": artifact("samples.blend"),
            "review_pages": pages, "repetition": False,
            **{k: measured[k] for k in ("gap_mm", "reason", "request") if k in measured}}


def samples(folder, card, proposal, workspace, agr_root, blender, sha, write):
    task_file = folder / "window-task.json"
    task = json.loads(task_file.read_text(encoding="utf-8-sig"))
    if task["proposal"] != card["digest"]:
        raise ValueError("The window request belongs to another wall proposal")
    wall = card["wall_workflow"]
    inputs = {key: (workspace / wall[key]).resolve(strict=True)
              for key in ("image", "scene", "plan", "evidence", "working_scene")}
    inputs["geometry"] = inputs["plan"].with_name("geometry.npz")
    for key, path in inputs.items():
        if not path.resolve(strict=True).is_relative_to(folder) or sha(path) != task["hashes"][key]:
            raise ValueError(f"Accepted wall evidence changed: {key}")
    _, _, _, groups = wall_inputs(folder, {**proposal, "digest": card["digest"]}, sha)
    tools = Path(__file__).parent
    measure = tools / "window_measure.py"
    dependencies = [measure, task_file, tools / "window_workflow.py",
                    *sorted(tools.glob("window_build*.py")),
                    agr_root / "adapters/max/agr_tools/windowgen_core.py",
                    tools / "body_readback.py", agr_root / "docs/library/EVIDENCE.json",
                    *(agr_root / "library/windows" / name for name in
                      ("catalogue.json", "window_types.json", "standard.json"))]
    fingerprint = hashlib.sha256("".join(sha(p) for p in dependencies).encode()).hexdigest()
    previous = card.get("window_workflow", {})
    # A temporarily unavailable matching library file may become available on retry.
    if (previous.get("fingerprint") == fingerprint and previous.get("files")
            and not previous.get("unavailable_candidates")
            and all(Path(p).is_file() and sha(Path(p)) == value
                    for p, value in previous.get("library_assets", {}).items())
            and all((workspace / p).is_file() and sha(workspace / p) == value
                    for p, value in previous["files"].items())):
        return previous
    from window_build import run_windows
    root = folder / "window-runs"
    root.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(dir=root, prefix="samples-"))
    types = run / "window-types.json"
    out = run / "build"
    try:
        _run([sys.executable, "-B", "-I", measure, inputs["plan"], inputs["evidence"],
              inputs["geometry"], types])
        inventory = json.loads(types.read_text(encoding="utf-8"))
        result = run_windows(agr_root=agr_root, blender=blender, types=types,
                             source_scene=inputs["working_scene"], body_scene=inputs["scene"],
                             wall_names=groups["walls"], out=out)
        def relative(name):
            file = (out / name).resolve(strict=True)
            if not file.is_relative_to(run):
                raise ValueError("Window output is outside the new review version")
            return file.relative_to(workspace).as_posix()
        pages = [relative(page) for page in result["review_pages"]]
        if not pages or sorted(i["source_name"] for i in inventory["instances"]) != sorted(groups["windows"]):
            raise ValueError("Incomplete review pages or window inventory")
        native = json.loads((out / result["native"]).read_text(encoding="utf-8"))
        recipes = json.loads((out / "sample-input.json").read_text(encoding="utf-8"))["samples"]
        if sorted(s["id"] for s in native["samples"]) != sorted(t["id"] for t in inventory["types"]):
            raise ValueError("Saved sample types differ from the measurements")
        record = {"fingerprint": fingerprint, "status": "awaiting_window_sample_review",
                  "scene": relative(result["scene"]), "native": relative(result["native"]),
                  "review_pages": pages, "inventory": types.relative_to(workspace).as_posix(),
                  "openings": len(inventory["instances"]), "types": len(inventory["types"]),
                  "unavailable_candidates": [s["recipe"]["library_unavailable"] for s in recipes
                                             if s["recipe"].get("library_unavailable")],
                  "library_assets": {s["recipe"]["path"]: s["recipe"]["sha256"] for s in recipes
                                     if s["recipe"]["source"] == "library"},
                  "samples": [{k: s[k] for k in ("id", "count_on_floor", "construction", "size_m",
                                                "front_setback_m", "clearances_m", "asset")}
                              for s in native["samples"]]}
        record["files"] = {p: sha(workspace / p) for p in
                           [record["scene"], record["native"], record["inventory"], *pages]}
        return record
    except Exception as exc:
        write(run / "failure.json", {"error": str(exc)})
        raise ValueError(f"Window sampling stopped in {run.relative_to(workspace)}: {exc}") from exc
