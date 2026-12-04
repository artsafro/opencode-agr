"""Versioned preparation and construction of a measured, explicitly scoped wall pilot."""
import json
import sys
import tempfile
from pathlib import Path

from body_run import _run, run_body


def approved_plan_inputs(folder, card, proposal, sha):
    from wall_planning import _checked, register

    def read(path):
        return json.loads(path.read_bytes())

    approval = card["wall_planning"]
    if approval["status"] != "awaiting_wall_plan_review":
        raise ValueError("This job has no checked wall plan awaiting review")
    registered = register(folder, card, proposal)
    task_file = Path(registered["task_file"])
    task = read(task_file)
    root = folder.parent.parent
    def artifact(key):
        path = (root / approval[key]).resolve(strict=True)
        if not path.is_relative_to(task_file.parent.resolve()):
            raise ValueError(f"Wall plan asset belongs to a different job: {key}")
        return path

    manifest, scene = artifact("plan"), artifact("scene")
    image, check_file = artifact("image"), artifact("check")
    directory = manifest.parent
    receipt = _checked(directory / "request.json", directory / "parts.json", directory)
    if (receipt != read(check_file) or check_file != directory / "check.json"
            or image != directory / receipt["plan"]["picture"] or manifest != directory / "modelling_plan.json"
            or receipt["plan"]["picture_sha256"] != approval["picture_sha256"]):
        raise ValueError("The reviewed wall plan or check receipt changed")
    plan = read(manifest)
    split = scene.with_name("split.json")
    if (plan["inputs"]["scene"]["sha256"] != sha(scene)
            or plan["inputs"]["split"]["sha256"] != sha(split)
            or plan["inputs"]["evidence"]["sha256"] != sha(task_file)):
        raise ValueError("The checked wall plan no longer matches its native floor or selection")
    selection = Path(task["selection"])
    selected = {r["part"]: r["names"] for r in read(selection)["groups"]}
    expected = {(part, name) for part, names in selected.items() for name in names}
    if expected != {(r["layer"], r["name"]) for r in read(split)["objects"]}:
        raise ValueError("Native floor and accepted selection differ")
    roles = {}
    for key, cls in (("walls", "wall"), ("windows", "window")):
        matches = [g["part"] for g in task["groups"] if g["class"] == cls and not g["deferred"] and g["count"]]
        if len(matches) != 1:
            raise ValueError(f"Expected one accepted {cls} group for the measured one-floor builder")
        roles[key] = matches[0]
    names = {key: selected[part] for key, part in roles.items()}
    scope = {"schema": "accepted-wall-plan/1", "job": folder.name, "proposal": card["digest"],
             "source_sha256": task["source_sha256"], "selection_digest": task["selection_digest"],
             "plan_sha256": sha(manifest), "picture_sha256": sha(image), "scene_sha256": sha(scene),
             "groups": roles, "counts": {k: len(v) for k,v in names.items()},
             "build": ["walls"], "reference_only": ["windows"]}
    return scope, scene, selection, names, image


def wall_inputs(folder, proposal, sha):
    task = json.loads((folder / "wall-task.json").read_text(encoding="utf-8-sig"))
    if task["job"] != folder.name or task["proposal"] != proposal["digest"]:
        raise ValueError("Wall task authorization does not cover this job/proposal")
    jobs = folder.parent.resolve()
    def artifact(key):
        f = (jobs / task[key]).resolve(strict=True)
        if not f.is_relative_to(jobs) or sha(f) != task[key + "_sha256"]:
            raise ValueError(f"Review input changed: {key}")
        return f
    scene, selection, deferred = (artifact(k) for k in ("scene", "selection", "deferred_selection"))
    if sha(scene.with_name("assign.json")) != task["assign_sha256"]:
        raise ValueError("Working scene assignments changed")
    def groups(path):
        s = json.loads(path.read_text(encoding="utf-8"))
        if s["source_sha256"] != proposal["source_sha256"]:
            raise ValueError("Selection belongs to a different source")
        return {g["part"]: g["names"] for g in s["groups"]}
    main, other = groups(selection), groups(deferred)
    names = {k: (other if k == "deferred" else main)[key] for k, key in task["groups"].items()}
    all_names = [n for group in names.values() for n in group]
    if {k: len(v) for k, v in names.items()} != task["counts"] or len(set(all_names)) != len(all_names):
        raise ValueError("Approved wall pilot groups differ from the disjoint reviewed inventory")
    return task, scene, selection, names


def execute(folder, proposal, through, *, agr, blender, sha, write, accepted_inputs=None):
    task, scene, selection, names = accepted_inputs or wall_inputs(folder, proposal, sha)
    tools = Path(__file__).resolve().parent
    revision_worker, measure_worker = tools / "split_revision.py", tools / "body_measure.py"
    scripts = [revision_worker, measure_worker, tools / "body_run.py", tools / "body_readback.py",
               tools / "wall_workflow.py"]
    import hashlib
    task_key = (json.dumps(task, sort_keys=True) if accepted_inputs else sha(folder / "wall-task.json"))
    run_id = hashlib.sha256(("".join(sha(p) for p in scripts) + task_key).encode()).hexdigest()[:20]
    root = folder / "wall-runs" / run_id
    root.mkdir(parents=True, exist_ok=True)
    ledger = root / "checkpoints.json"
    stages = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else {}
    def checkpoint(stage, files, perform):
        if stage not in stages:
            destination = Path(tempfile.mkdtemp(prefix=stage+"-", dir=root))
            try:
                perform(destination)
            except Exception as exc:
                write(destination / "failure.json", {"stage": stage, "error": str(exc)})
                raise ValueError(f"{stage}: {exc} (evidence: {destination.relative_to(folder.parent.parent)})") from exc
            stages[stage] = {"dir": destination.name, "files": {f: sha(destination / f) for f in files}}
            write(ledger, stages)
        dest = (root / stages[stage]["dir"]).resolve(strict=True)
        if dest.parent != root.resolve() or any(sha(dest / f) != stages[stage]["files"][f] for f in files):
            raise ValueError(f"Saved {stage} checkpoint was modified; preserve it for review")
        return dest

    def worker(blend, script, args):
        _run([blender, "-b", "--factory-startup", "--disable-autoexec", "--offline-mode", "-t", "2",
              blend, "--python-exit-code", "2", "--python", script, "--", *args])

    def revise(dest):
        packet = dest / "assign_changes.json"
        write(packet, {k: names[k] for k in ("windows", "decor", "deferred")})
        worker(scene, revision_worker, [packet, dest])
    if accepted_inputs:
        working_scene, revision_file = scene, scene.with_name("readback.json")
    else:
        revision = checkpoint("revise", ["scene_layers_revised.blend", "revision.json"], revise)
        working_scene, revision_file = revision / "scene_layers_revised.blend", revision / "revision.json"
    result = {"job": folder.name, "working_scene": str(working_scene), "revision": str(revision_file),
              "status": "working_copy_revised", "counts": task["counts"]}
    if through == "revise":
        return result

    def measure(dest):
        ids = [task["groups"][k] for k in ("walls", "windows")] if accepted_inputs else []
        worker(working_scene, measure_worker, ["extract", selection, dest, *ids])
        _run([sys.executable, "-B", "-I", measure_worker, "measure", selection, dest, *ids])
        m = json.loads((dest / "measurements.json").read_text(encoding="utf-8"))
        if (m["source_sha256"] != proposal["source_sha256"] or m["selection_sha256"] != sha(selection)
                or {r["window"] for r in m["openings"]} != set(names["windows"])):
            raise ValueError("Measurement failed to account for the exact approved window references")
    measured = checkpoint("measure", ["BodyPlan.json", "measurements.json"], measure)
    result.update(status="measured", plan=str(measured / "BodyPlan.json"),
                  evidence=str(measured / "measurements.json"))
    if through == "measure":
        return result

    def build(dest):
        run_body(agr=agr, blender=blender, plan=measured / "BodyPlan.json",
                 evidence=measured / "measurements.json", source_scene=working_scene, wall_names=names["walls"],
                 detail_xy=task.get("detail_xy_m"), out=dest / "body")
    built = checkpoint("build", ["body/body.blend", "body/review.png", "body/native_readback.json",
                                 "body/build.json"], build) / "body"
    stats = json.loads((built / "native_readback.json").read_text(encoding="utf-8"))
    result.update(status="awaiting_wall_visual_review", scene=str(built / "body.blend"),
                  image=str(built / "review.png"), readback=str(built / "native_readback.json"),
                  quads=stats["quads"], openings=stats["openings"])
    return result
