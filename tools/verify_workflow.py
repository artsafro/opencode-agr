"""Exercise the stdio service, synthetic consent, isolated Blender build and FBX readback."""
import json
import sys
import tempfile
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client


async def verify():
    tools_folder = Path(__file__).resolve().parent
    fixture = tools_folder.parent / "fixtures/synthetic-agr-probe.fbx"
    with tempfile.TemporaryDirectory(dir=tools_folder.parent) as tmp:
        # Only redirect the server's project storage. Execute the same tools and binaries.
        bootstrap = ("import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
                     "import agr_workflow as w;w.ROOT=Path(sys.argv[2]);w.JOBS=w.ROOT/'jobs';w.mcp.run()")
        server = StdioServerParameters(command=sys.executable, args=["-B", "-c", bootstrap, str(tools_folder), tmp])
        checked = False

        async def answer(ctx, params):
            assert params.mode == "form"
            assert "QA_Fixture" in params.message and "WALL_01" in params.message
            return types.ElicitResult(action="accept", content={"approve": checked})

        async with stdio_client(server) as (reader, writer):
            async with ClientSession(reader, writer, elicitation_callback=answer) as client:
                await client.initialize()

                async def call(name, **args):
                    result = await client.call_tool(name, args)
                    assert not result.isError, (name, result.content)
                    return json.loads(result.content[0].text)

                facts = await call("inspect_fbx", source=str(fixture), mode="geometry")
                assert facts["mesh_count"] == 1 and facts["triangles"] == 12
                summary = await call("elevation_bands", source=str(fixture), name_contains="Shell")
                assert summary["bands"] == [{"min_m": 0.0, "max_m": 2.0, "count": 1}]
                budget = {"vpm": 100, "npm": 100}
                draft = {"object_id": "QA_Fixture", "synthetic": True, "source_tier": "A",
                         "sources": [{"kind": "synthetic", "reference": fixture.name, "sha256": facts["sha256"]}],
                         "triangle_budget": budget, "parts": [{"id": "WALL_01", "part_class": "wall",
                         "sources": [{"kind": "object", "reference": "AGR_PROBE_Shell"}],
                         "operation": "keep", "triangle_budget": budget}]}
                proposal = dict(job="QA_Fixture", source=str(fixture), scenario="oks-vpm", pilot="One synthetic shell",
                                parts_list=draft, export_fbx=True)
                assert (await client.call_tool("propose", {**proposal, "scenario": "oks-npm-lite"})).isError
                state = await call("propose", **proposal)
                consent = dict(job=proposal["job"], proposal_digest=state["digest"])
                recipe = [{"part": "WALL_01", "op": "copy", "names": ["AGR_PROBE_Shell"]}]
                assert (await client.call_tool("build_pilot", {**consent, "parts": recipe})).isError
                assert (await client.call_tool("confirm_pilot", consent)).isError
                image = await client.call_tool("parts_preview", {**consent, "groups": [
                    {"part": "WALL_01", "names": ["AGR_PROBE_Shell"], "note": "Fixture wall"}]})
                assert not image.isError and any(item.type == "image" for item in image.content), [item.text for item in image.content if item.type == "text"]
                assert (await call("confirm_pilot", **consent))["stage"] == "awaiting_gate1"
                checked = True
                assert (await call("confirm_pilot", **consent))["stage"] == "approved_pilot"
                result = await call("build_pilot", **consent, parts=recipe)
                assert result["metrics"]["parts"]["WALL_01"]["triangles"] == 12
                artifact = dict(job=proposal["job"], version="v001")
                assert (await call("review_result", **artifact))["output_sha256"] == result["output_sha256"]
                assert (await client.call_tool("preview", artifact)).content[0].type == "image"
                exported = await call("export_pilot", **artifact)
                assert exported["metrics"]["parts"]["WALL_01"]["triangles"] == 12
                assert exported["sha256"] == (await call("export_pilot", **artifact))["sha256"]
                final = await call("state", job=proposal["job"])
                assert final["stage"] == "awaiting_visual_review" and final["version"] == "v001"
                print(json.dumps({"status": "ok", "fixture": facts["sha256"], "bounds_m": facts["bounds_m"],
                      "stage": final["stage"], "scene_triangles": 12, "reimported_fbx_triangles": 12,
                      "image": True, "unchecked_consent_blocked": True}, indent=2))


if __name__ == "__main__":
    anyio.run(verify)
