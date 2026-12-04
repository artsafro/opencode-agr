"""Register a planning-only wall task from a reviewed job and render the agent's recipe."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def _bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_bytes(value)).hexdigest()


def _sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _read(path):
    return json.loads(path.read_bytes())


def register(folder, card, proposal):
    """Called under the job lock. Authenticate the accepted overlay against its source and PNG."""
    folder = Path(folder)
    decision = card.get("composition_decision", {})
    review = card.get("parts_review", {})
    if (card.get("stage") != "parts_accepted" or decision.get("scope") != "parts_composition"
            or proposal.get("scenario") != "oks-vpm" or proposal.get("job") != folder.name
            or decision.get("job") != folder.name or _digest(proposal) != card.get("digest")
            or decision.get("proposal_digest") != card["digest"]
            or review.get("proposal_digest") != card["digest"]
            or not decision.get("message_id") or not decision.get("session_id")):
        raise ValueError("A current accepted parts composition is required for a wall plan")
    selection_key = decision["selection_digest"]
    if (review.get("selection_digest") != selection_key or len(selection_key) != 64
            or any(c not in "0123456789abcdef" for c in selection_key)):
        raise ValueError("Stale accepted wall planning selection")
    review_dir = folder / "proposals" / card["digest"] / selection_key
    selection = _read(review_dir / "selection.json")
    scene = Path(proposal["source"]).resolve(strict=True)
    if (_digest(selection) != selection_key or selection.get("job") != folder.name
            or selection.get("digest") != card["digest"] or Path(selection["source"]).resolve() != scene
            or _sha(scene) != proposal["source_sha256"] or selection["source_sha256"] != proposal["source_sha256"]
            or decision["source_sha256"] != proposal["source_sha256"]
            or _sha(review_dir / "parts.png") != decision["image_sha256"]
            or review["image_sha256"] != decision["image_sha256"]):
        raise ValueError("Reviewed wall planning inputs changed")
    parts = {p["id"]: p["part_class"] for p in proposal["parts_list"]["parts"]}
    accepted, deferred = set(decision["accepted_parts"]), set(decision["deferred_parts"])
    if (accepted & deferred or accepted | deferred != set(parts)
            or {g["part"] for g in selection["groups"]} != set(parts)):
        raise ValueError("Accepted and deferred parts must cover the reviewed selection")
    deferred_names = set(card.get("deferred_meshes", []))
    groups = []
    for group in selection["groups"]:
        part = group["part"]
        names = set(group["names"])
        omitted = part in deferred
        if ((group.get("excluded") and not omitted) or (omitted and not names <= deferred_names)
                or (not omitted and names & deferred_names)):
            raise ValueError("Deferred membership differs from the accepted selection")
        groups.append({"part": part, "class": parts[part], "count": len(names), "deferred": omitted})
    if not any(g["class"] == "wall" and g["count"] and not g["deferred"] for g in groups):
        raise ValueError("No accepted wall objects in this selection")
    task = {"schema": "wall-composition-planning/1", "job": folder.name,
            "scope": "planning_only", "source": str(scene), "source_sha256": proposal["source_sha256"],
            "proposal_digest": card["digest"], "selection_digest": selection_key,
            "selection": str(review_dir / "selection.json"), "review_image": str(review_dir / "parts.png"),
            "image_sha256": decision["image_sha256"], "decision_message": decision["message_id"],
            "decision_session": decision["session_id"], "groups": groups}
    task_dir = folder / "wall-planning" / _digest(task)
    task_dir.mkdir(parents=True, exist_ok=True)
    record = task_dir / "task.json"
    if record.exists():
        if _read(record) != task:
            raise ValueError("Registered wall plan task was modified")
    else:
        with TemporaryDirectory(dir=task_dir) as temp:
            pending = Path(temp) / "task.json"
            pending.write_bytes(_bytes(task))
            pending.rename(record)
    return {"status": "preparing_wall_plan", "task_file": str(record),
            "source_sha256": proposal["source_sha256"], "groups": groups}


def _run(args, timeout):
    run = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                         env={**os.environ, "PYTHONUTF8": "1"})
    if run.returncode:
        raise ValueError((run.stdout + run.stderr).decode("utf-8", errors="replace")[-3200:])


def _native_split(task_file, task, proposal, blender):
    from parts_preview import render as render_source_groups
    from PIL import Image

    helper = Path(__file__).with_name("wall_planning_scene.py")
    code_key = _digest([_sha(helper), _sha(helper.with_name("split_revision.py")),
                        _sha(helper.with_name("parts_preview.py")), _sha(Path(__file__))])
    destination = task_file.parent / ("native-" + code_key)
    if not destination.exists():
        with TemporaryDirectory(dir=task_file.parent) as temp:
            work = Path(temp) / "native"
            work.mkdir()
            _run([str(blender), "-b", "--factory-startup", "--disable-autoexec", "--offline-mode",
                  "-t", "2", "--python-exit-code", "2", "--python", str(helper), "--",
                  str(task_file), str(work)], 480)
            selected = _read(Path(task["selection"]))
            render_source_groups(selected, work)
            # Keep the two native projection panels, without the previous Gate-1 sheet framing.
            with Image.open(work / "parts.png") as rendered:
                rendered.crop((36, 125, 997, 716)).save(work / "floor_views.png")
            (work / "parts.png").unlink()
            (work / "geometry.npz").unlink()
            readback = _read(work / "readback.json")
            split = {"schema": "agr-oks-split/1", "status": "accepted",
                     "approval_ref": task["decision_session"] + "/" + task["decision_message"],
                     "scene_sha256": readback["scene_sha256"], "object": proposal["parts_list"]["object_id"],
                     "layers": readback["layers"], "objects": readback["objects"]}
            (work / "split.json").write_bytes(_bytes(split))
            (work / "native_receipt.json").write_bytes(_bytes({
                k: _sha(work / k) for k in ("readback.json", "floor.blend", "floor_views.png", "split.json")}))
            work.rename(destination)
    receipt = _read(destination / "native_receipt.json")
    if any(_sha(destination / k) != receipt[k]
           for k in ("readback.json", "floor.blend", "floor_views.png", "split.json")):
        raise ValueError("Saved corrected floor or native readback changed")
    actual = _read(destination / "split.json")
    groups = {g["part"]: g["class"] for g in task["groups"]}
    expected = {(g["part"], groups[g["part"]], n) for g in _read(Path(task["selection"]))["groups"]
                for n in g["names"]}
    rows = {(e["layer"], e["family"], e["name"]) for e in actual["objects"]}
    if (rows != expected or len(rows) != len(actual["objects"])
            or actual["scene_sha256"] != receipt["floor.blend"] or actual["layers"] != list(groups)):
        raise ValueError("Corrected native split does not match the accepted composition")
    return destination


def _checked(request_file, parts_file, directory=None):
    from dt_ai.parts.proposal_check import check_proposal

    result = check_proposal(request_file, parts_file, directory)
    if result["status"] != "pass":
        raise ValueError(" | ".join(item["message"] for item in result["reasons"]))
    if result["request_sha256"] != _sha(request_file) or result["parts_sha256"] != _sha(parts_file):
        raise ValueError("Checked modelling request or PartsList changed")
    if directory:
        checked = result["plan"]
        if (checked["manifest_sha256"] != _read(request_file)["step3_plan_sha256"]
                or checked["picture"] != "modelling_plan.png"
                or checked["picture_sha256"] != _sha(directory / checked["picture"])):
            raise ValueError("Checked planning sheet changed")
    return result


def render(folder, card, proposal, recipe, *, live,
           blender=Path("C:/Program Files/Blender Foundation/Blender 5.1/blender.exe")):
    """Prepare a corrected copy only and admit the agent's own method and sheet through D466."""
    registration = register(folder, card, proposal)
    task_file = Path(registration["task_file"])
    task = _read(task_file)
    groups = {g["part"]: g for g in task["groups"]}
    fields = {"simplification_cm", "simplification", "typical_floors", "expected_triangles",
              "planning_ceiling_triangles", "comparison", "rows", "body", "windows"}
    has_windows = any(g["class"] in {"frame", "window"} and not g["deferred"] for g in groups.values())
    if set(recipe) != fields and not (not has_windows and set(recipe) == fields - {"windows"}):
        raise ValueError(f"Provide these method and recipe fields: {sorted(fields)}")
    decisions = []
    operations = {}
    for row in recipe["rows"]:
        part = row["part"]
        if (part not in groups or part in operations or
                set(row) - {"build_as", "library_ref"} != {"part", "operation", "representation", "reason"}):
            raise ValueError("Provide one row per registered group with operation, representation and reason")
        group = groups[part]
        if ((row["operation"] == "omit") != group["deferred"]
                or (group["deferred"] and row["representation"] != "not_shown")):
            raise ValueError(f"Keep the exact deferred scope for {part}")
        operations[part] = {k: row[k] for k in ("operation", "build_as", "library_ref")
                            if row.get(k) is not None}
        if group["count"]:
            decisions.append({"layer": part, "family": group["class"],
                              "representation": row["representation"], "reason": row["reason"]})
    if set(operations) != set(groups):
        raise ValueError("Plan all groups from the current composition")
    parts = {**proposal["parts_list"], "parts": [
        {**{k: v for k, v in p.items() if k not in {"build_as", "library_ref"}}, **operations[p["id"]]}
        for p in proposal["parts_list"]["parts"]
        if not groups[p["id"]]["deferred"]]}
    request = {"scenario": proposal["scenario"], "stage": "body", "goal": "model",
               "body": recipe["body"]}
    if recipe.get("windows") is not None:
        request["windows"] = recipe["windows"]
    with TemporaryDirectory(dir=task_file.parent) as temp:
        draft = Path(temp)
        (draft / "request.json").write_bytes(_bytes(request))
        (draft / "parts.json").write_bytes(_bytes(parts))
        _checked(draft / "request.json", draft / "parts.json")
    native = _native_split(task_file, task, proposal, blender)
    canonical_recipe = {k: recipe[k] for k in fields - {"body", "windows", "rows"}}
    # Include the method statements checked by D466 in the actual visual review, verbatim.
    for row in decisions:
        if groups[row["layer"]]["deferred"]:
            continue
        if row["family"] == "wall":
            method = recipe["body"]
            description = [f"{method['operation']} / {method['input']}",
                           "Обмеры: " + " · ".join(method["measurements"]),
                           "Приёмка: " + " · ".join(method["acceptance_material"])]
        elif row["family"] in {"window", "frame"}:
            method = recipe["windows"]
            description = [method[key] for key in ("type_determination", "library_match", "generator_when")]
        else:
            description = []
        row["reason"] = "\n".join([row["reason"], *description])
    canonical_recipe.update(schema="agr-oks-modelling-recipe/1", profile="vpm",
                            split_sha256=_sha(native / "split.json"), rows=decisions)
    worker = Path(live) / "tools/methods/body/modelling_plan.py"
    font = Path("C:/Windows/Fonts/segoeui.ttf")
    version = _digest([canonical_recipe, request, parts, _sha(worker), _sha(font), _sha(native / "native_receipt.json")])
    destination = task_file.parent / version
    if not destination.exists():
        with TemporaryDirectory(dir=task_file.parent) as temp:
            work = Path(temp)
            (work / "recipe.json").write_bytes(_bytes(canonical_recipe))
            out = work / "output"
            _run([sys.executable, "-B", "-I", str(worker), str(native / "split.json"),
                  str(native / "floor.blend"), str(work / "recipe.json"), str(out),
                  "--font", str(font), "--evidence", str(task_file), "--split-image",
                  str(native / "floor_views.png"), "--reference-image", task["review_image"]], 90)
            # Pin only the exact bytes just generated by the canonical producer.
            trusted = {**request, "step3_plan_sha256": _sha(out / "modelling_plan.json")}
            (out / "request.json").write_bytes(_bytes(trusted))
            (out / "parts.json").write_bytes(_bytes(parts))
            (work / "recipe.json").rename(out / "recipe.json")
            check = _checked(out / "request.json", out / "parts.json", out)
            (out / "check.json").write_bytes(_bytes(check))
            out.rename(destination)
    stored = _read(destination / "request.json")
    if ({k: v for k, v in stored.items() if k != "step3_plan_sha256"} != request
            or _sha(destination / "parts.json") != _digest(parts)
            or _sha(destination / "recipe.json") != _digest(canonical_recipe)):
        raise ValueError("Saved modelling proposal no longer matches the submitted method")
    checked = _checked(destination / "request.json", destination / "parts.json", destination)
    if checked != _read(destination / "check.json"):
        raise ValueError("Stored proposal-check receipt changed")
    picture = checked["plan"]
    return {**registration, "status": "awaiting_wall_plan_review",
            "image": str(destination / picture["picture"]), "picture_sha256": picture["picture_sha256"],
            "plan": str(destination / "modelling_plan.json"), "canonical_status": "pending_picture_acceptance",
            "check": str(destination / "check.json"), "scene": str(native / "floor.blend")}


