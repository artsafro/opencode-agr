-- One-shot Viz Tools audit. Runs in the explicitly selected idle 3ds Max.
-- Load this checkout's Python file without installing modules or changing sys.path.
(
    local root = @"@@HOME@@\.max-viz\src\viz\viz_core.py"
    if not doesFileExist root do throw "Missing src/viz/viz_core.py"
    if root == undefined or (findString root "'") != undefined do throw "Unsupported audit path"
    global OCVizAuditResult = undefined
    local expr = "(lambda v: __import__('json').dumps(dict(summary=v['summary'](), layers=v['layer_stats']()[:30], heavy=[list(r[:4])+[r[4][:6]] for r in v['heavy_objects'](15)]), ensure_ascii=True))(__import__('runpy').run_path(r'" + root + "'))"
    python.Execute ("import pymxs as _oc_mx\n_oc_mx.runtime.OCVizAuditResult = " + expr)
    if OCVizAuditResult == undefined do throw "Viz audit did not return data"
    OCVizAuditResult
)
