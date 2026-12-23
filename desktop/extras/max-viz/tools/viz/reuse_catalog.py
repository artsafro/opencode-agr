"""Rank local references, using AGR Pilot's stage-before-tags policy (c608446).
No code from jobs is imported. The accepted manifest binds every proposed variant.
"""

import ast
import difflib
import hashlib
import json
import re
import zipfile
from pathlib import Path

TERMS = {
    "osm": r"open[\s_-]*street[\s_-]*maps?|\bosm\b|осм\b|осм[\s-]*карт",
    "site": r"ген\s*план|генеральн\w*\s+план|site\s*plan|master\s*plan|благоустрой|генплан|\bгп\b",
    "context": r"окружен|застройк|контекстн\w* дом|соседн\w+ здани|surroundings|cityscape|building footprints",
    "registration": r"привяз|совмест|совмещ|registration|align|геодез",
    "pdf": r"\bpdf\b|пдф",
    "geojson": r"geo\s*json|геоджсон",
    "dxf": r"\bdxf\b|дхф",
    "fbx": r"\bfbx\b",
    "roads": r"дорог|проезд|тротуар|road|curb|бордюр",
    "material": r"материал|material|multi/sub",
    "render": r"рендер|визуализац|render|corona|освещен|light(ing)?",
    "camera": r"камер|camera",
    "textures": r"текстур|texture|bitmap|\buvw?\b",
    "vegetation": r"раститель|озелен|лесопарк|деревь|forest pack|vegetation",
    "audit": r"аудит|audit|проверка сцены",
}
SITE = {"osm", "site", "geojson", "context", "roads"}
RULES = {
    "scene": ["K005", "D009"],
    "material": ["K003"],
    "render": ["K002"],
    "audit": ["K001"],
    "osm": ["K006"],
    "site": ["K006"],
    "context": ["K006"],
}
BAD = re.compile(
    r'(?i)(?:[a-z]:[\\/]|\\\\[^\s\\]+\\|(?:^|["\s=])/(?:home|users|tmp|mnt|var|opt|data|root|etc)/|https?://|(?:password|api[_-]?key|secret|token)\s*[:=]|sk-[a-z0-9]{12})'
)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def terms(text):
    value = text.casefold().replace("_", " ")
    return {key for key, pattern in TERMS.items() if re.search(pattern, value)}


def words(text):
    return set(re.findall(r"[^\W_]{4,}", text.casefold())) - set(
        "надо сделать нужно подготовить создать моделировать проект объект работу необходимо".split()
    )


def local_json(path):
    if path.resolve() != path or path.stat().st_nlink != 1 or path.stat().st_size > 2_000_000:
        raise ValueError("Unsafe catalogue path")
    return json.loads(path.read_bytes())


def accepted(dirs):
    for d in dirs:
        try:
            folder = d / "accepted"
            if not (folder / "receipt.json").exists():
                continue
            receipt = local_json(folder / "receipt.json")
            card = local_json(folder / "passport.json")
            if (
                receipt["phase"] != card["phase"]
                or card["phase"] != "accepted"
                or receipt["profile"] != card["profile"]
                or card["profile"] != "MaxViz"
                or receipt["job"] != d.name
                or card["job"] != d.name
                or receipt["project"] != card["project"]
                or not card["verification"]["passed"]
            ):
                continue
            manifest = {i["file"]: i["sha256"] for i in local_json(folder / "manifest.json")["files"]}
            offers = [x for x in card.get("offers", []) if manifest.get(x["file"]) == x["sha256"]]
            retro = card["retrospective"]
            source = " ".join(str(Path(x).suffix) for x in card["sources"] if len(x) < 256)
            text = " ".join([card["task"], source, *retro["reusable"], *(x["use"] for x in offers)])
            tags = terms(text)
            if card["scenario"] == "site":
                tags.add("site")
            yield dict(card=card, folder=folder, receipt=receipt, offers=offers, tags=tags, text=text)
        except (ValueError, TypeError, KeyError, OSError, AttributeError):
            continue


def approved_bytes(row, offer):
    """Recover just the declared UTF-8 source, never the scene or a data member."""
    f = row["folder"] / "delivery.zip"
    if f.resolve() != f or f.stat().st_nlink != 1:
        raise ValueError("Unsafe archive")
    with f.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != row["receipt"]["sha256"]:
            raise ValueError("Archive changed")
        stream.seek(0)
        with zipfile.ZipFile(stream) as z:
            if z.getinfo(offer["file"]).file_size > 200000:
                raise ValueError("Source too large")
            code = z.read(offer["file"])
    if sha(code) != offer["sha256"]:
        raise ValueError("Source changed")
    inspect_source(offer["file"], code, row["card"])
    return code


def inspect_source(name, data, card):
    if len(data) > 200000 or not data.strip():
        raise ValueError("Use a small source module")
    text = data.decode("utf-8-sig")
    if BAD.search(text) or re.search(r'(?i)(?:["\x27])(?:/|\\\\|\.\.[\\/])', text):
        raise ValueError("Remove embedded absolute paths, outside paths and private settings")
    for label in (card["object"], card["project"], card["job"]):
        if len(label) >= 6 and label.lower() in text.lower():
            raise ValueError("Keep project names in the job")
    if name.lower().endswith(".py"):
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and (BAD.search(node.value) or node.value.startswith(("/", "\\\\")))
            ):
                raise ValueError("Use job-relative data")
        return sha(ast.dump(tree).encode())
    if not name.lower().endswith((".ms", ".js", ".lua")):
        raise ValueError("Expected py, ms, js or lua")
    return sha("\n".join(s.strip() for s in text.splitlines() if s.strip()).encode())


def compare(rows, name, raw, card):
    """Pilot tools/reuse_candidates.py, compare accepted sources only."""
    key = inspect_source(name, raw, card)
    similar = []
    lines = raw.decode("utf-8-sig").splitlines()
    for row in rows:
        for item in row["offers"]:
            if item["normalized"] == key:
                approved_bytes(row, item)
                return dict(existing=item["id"], normalized=key)
            if Path(item["file"]).suffix != Path(name).suffix:
                continue
            try:
                prior = approved_bytes(row, item).decode("utf-8-sig").splitlines()
            except (ValueError, OSError, zipfile.BadZipFile, KeyError, SyntaxError):
                continue
            diff = difflib.SequenceMatcher(None, lines, prior, autojunk=False)
            if diff.real_quick_ratio() >= 0.60 and len(lines) * len(prior) < 4_000_000:
                ratio = diff.ratio()
                if ratio >= 0.60:
                    similar.append([round(ratio, 3), item["id"]])
    return dict(normalized=key, similar=sorted(similar, reverse=True)[:4])


def brief(items):
    out = []
    for item in items:
        clean = re.sub(r"\s+", " ", item).strip()
        if BAD.search(clean):
            continue
        clean = re.sub(r"\bPID\s+\d+|\bcp-\S+", "…", clean, flags=re.I)
        if clean:
            out.append(clean[:210])
    return out[:3]


def search(dirs, repo, query, scenario="", project="", limit=5):
    wanted = terms(query)
    if scenario == "site":
        wanted.add("site")
    keywords = words(query)
    scored = []
    for row in accepted(dirs):
        card = row["card"]
        match = wanted & row["tags"]
        overlap = keywords & words(row["text"])
        same_site = bool(wanted & SITE and row["tags"] & SITE)
        if not match and not same_site and len(overlap) < 2:
            continue
        why = {}
        if same_site:
            why["stage"] = 23
        elif scenario == card["scenario"]:
            why["profile"] = 4
        if card["project"].casefold() == project.casefold():
            why["same_project"] = 8
        if match:
            why["tags"] = len(match) * 3
        if overlap:
            why["terms"] = min(6, len(overlap))
        retro = card["retrospective"]
        options = [
            {key: item[key] for key in ("id", "use", "test", "parent", "sha256")}
            for item in row["offers"]
        ]
        scored.append(
            dict(
                project=card["project"],
                job=card["job"],
                score=sum(why.values()),
                reasons=why,
                matches=sorted(match),
                accepted=card["acceptance"]["at"],
                worked=brief(retro["worked"]),
                pitfalls=brief(retro["failed"]),
                methods=brief(retro["reusable"]),
                variants=options,
                tools=[u["id"] for u in card.get("tool_runs", []) if u.get("ok")],
                evidence="accepted/RETRO.md",
                archive_sha256=row["receipt"]["sha256"],
            )
        )
    scored.sort(key=lambda item: (item["score"], item["accepted"]), reverse=True)
    distinct, other = [], []
    seen = set()
    for item in scored:
        (other if item["project"] in seen else distinct).append(item)
        seen.add(item["project"])
    cases = (distinct + other)[: max(1, min(limit, 8))]
    ids = {"D011", "D009", "K005"}
    for key in wanted:
        ids.update(RULES.get(key, []))
    references = []
    for name in ("decisions", "cases"):
        path = repo / "docs" / (name + ".md")
        if not path.is_file() or path.resolve() != path:
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            cols = [v.strip() for v in line.split("|")]
            if (
                len(cols) > 3
                and re.fullmatch("[DK][0-9]+", cols[1])
                and (cols[1] in ids or terms(cols[3]) & wanted)
            ):
                references.append(
                    dict(id=cols[1], reference="docs/" + name + ".md", excerpt=cols[3][:195])
                )
    tools = []
    if wanted & (SITE | {"pdf", "dxf", "registration"}) or any("site" in c["matches"] for c in cases):
        tools.append(
            dict(
                id="site-kit@1.0.0",
                tool="workspace_site_build",
                source="tools/viz/build_site.py",
                guide="docs/viz-reuse.md",
                supports="CAD PDF to DXF, FBX 7.0-7.4/ZIP or OSM GeoJSON polygons to local mesh data and optional MaxScript",
                limits="2D similarity, local planar data, no live scene changes. Inspect first. No raw PBF or raster extraction.",
            )
        )
    variants = {}
    for case in cases:
        for item in case["variants"]:
            variants.setdefault(item["id"], item)
    return dict(
        advisory=True,
        tags=sorted(wanted),
        references=references[:9],
        tools=tools,
        related=cases,
        variants=list(variants.values())[:8],
        notice="Use the current passport and current evidence. No prior approval or script execution is inherited.",
    )
