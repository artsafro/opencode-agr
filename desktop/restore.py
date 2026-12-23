"""Restore the two Windows profiles without touching chat history or credential stores."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
HOME = Path.home()
LOCAL = Path(os.environ["LOCALAPPDATA"])
ROAMING = Path(os.environ["APPDATA"])
PROFILES = {"opencode-agr": ("AGR", "AGR-DigitalTwin-pilot"), "opencode-maxviz": ("MaxViz", "max-viz")}


def render(src, paths):
    text = src.read_bytes().decode("utf-8")
    for key, folder in paths.items():
        text = text.replace("@@" + key + "_JSON@@", json.dumps(str(folder), ensure_ascii=False)[1:-1])
        text = text.replace("@@" + key + "_POSIX@@", folder.as_posix())
        text = text.replace("@@" + key + "@@", str(folder))
    if re.search(r"@@[A-Z_]+@@", text):
        raise ValueError(f"Unknown placeholder in {src.name}")
    if src.suffix in (".json", ".jsonc"):
        json.loads(text)
    if src.suffix == ".py":
        compile(text.lstrip("\ufeff"), str(src), "exec")
    return text.encode("utf-8")


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def reference(repo, name):
    def git(*args):
        try:
            return subprocess.check_output(["git", "-C", str(repo), *args], text=True,
                                           stderr=subprocess.DEVNULL, timeout=6).strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    return dict(path=str(repo), name="artsafro/" + name, head=git("rev-parse", "HEAD"),
                branch=git("branch", "--show-current") or "—")


def build(paths):
    plan, optional, dirs = {}, set(), set()
    for name, (mode, repo_name) in PROFILES.items():
        root = paths["ROOT"] / name
        profile = SOURCE / "profiles" / name
        for origin, dest in [(profile, root), (SOURCE / "shared/skills", root / ".opencode/skills")]:
            for src in origin.rglob("*"):
                if src.is_file():
                    rel = src.relative_to(origin)
                    if rel.parts[0] == "dot-opencode":
                        rel = Path(".opencode", *rel.parts[1:])
                    plan[dest / rel] = render(src, paths)
        for sub in ("jobs", "inputs", "previews", "projects", "checkpoints", ".opencode/progress"):
            dirs.add(root / sub)
        for sub in ("config", "scripts", "datafiles", "extensions"):
            dirs.add(root / ".opencode/blender-background" / sub)
        dirs.add(LOCAL / "OpenCode-Mnemos/stores" / name)
        cfg = json.loads(plan[root / "opencode.jsonc"])
        services = cfg["mcp"]["servers"]
        assert {"workspace", "maxdev", "maxviz", "blender", "autocad", "revit", "rizomuv", "mnemos"} <= services.keys()
        env = services["workspace"]["environment"]
        assert env["OC_CONTOUR"] == name and Path(env["OC_WORKSPACE"]) == root
        repo = Path(env["WORK_REFERENCE"])
        state = root / ".opencode/contour-state.json"
        index = root / ".opencode/project-chats.json"
        plan[state] = encoded(dict(profile=mode, directory=str(root), repository=reference(repo, repo_name),
                                   last=None, checked=datetime.now().astimezone().isoformat(timespec="minutes")))
        plan[index] = encoded(dict(schema=1, contour=name, links={}))
        optional.update([state, index])
        missing = [key for key, server in services.items() if not Path(server["command"][0]).is_file()]
        if missing:
            print(name, "MCP executables not found:", ", ".join(missing))
        if not repo.is_dir():
            print(name, "Reference repository missing:", repo)
    for src in (SOURCE / "plugins").glob("*/*"):
        if src.is_file() and src.name in ("plugin.toml", "init.js", "metrics.js", "studio.js"):
            plan[ROAMING / "rune-opencode.stable/plugins" / src.parent.name / src.name] = render(src, paths)
    plan[LOCAL / "OpenCode-Mnemos/mnemos_oc.py"] = render(SOURCE / "shared/mnemos_oc.py", paths)
    return plan, optional, dirs


def stage_path(dest, paths, path):
    for key in ("ROOT", "ROAMING", "LOCAL"):
        if path.is_relative_to(paths[key]):
            return dest / key / path.relative_to(paths[key])
    raise ValueError(path)


def write(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=HOME / "Documents/OpenCode")
    parser.add_argument("--pilot", type=Path, default=Path("C:/agr/OC-Pilot"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true")
    group.add_argument("--stage", type=Path)
    args = parser.parse_args()
    paths = dict(ROOT=args.root.resolve(), HOME=HOME, LOCAL=LOCAL, ROAMING=ROAMING, PILOT=args.pilot.resolve())
    manifest = json.loads((SOURCE / "sha256.json").read_text(encoding="utf-8-sig"))
    actual = {p.relative_to(SOURCE).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for sub in ("profiles", "shared", "plugins", "extras") for p in (SOURCE / sub).rglob("*")
              if p.is_file() and "__pycache__" not in p.parts}
    if actual != manifest:
        raise SystemExit("File list or checksums changed. Verify the source checkout.")
    plan, optional, dirs = build(paths)
    if args.stage:
        args.stage.mkdir(parents=True, exist_ok=False)
        for p, data in plan.items():
            write(stage_path(args.stage, paths, p), data)
        print("Staged", len(plan), "files in", args.stage)
        return
    changed = {}
    for p, data in plan.items():
        if p.exists() and (p in optional or p.read_bytes() == data):
            continue
        if p.resolve() != p:
            raise SystemExit(f"Unexpected link: {p}")
        changed[p] = data
    print(len(plan), "files checked,", len(changed), "to install or update")
    if not args.apply:
        print("Dry run. No changes.")
        return
    backup = LOCAL / "OpenCode-profile-backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    for p in changed:
        if p.exists():
            target = stage_path(backup, paths, p)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)
    if backup.exists():
        print("Backup:", backup)
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
    for p, data in changed.items():
        write(p, data)
    print("Done. Open both folders in OpenCode Desktop and review plugin permissions.")


if __name__ == "__main__":
    main()
