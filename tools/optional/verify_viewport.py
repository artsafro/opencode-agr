"""Probe the dedicated Blender process and close that exact process after the check."""
import asyncio
import os
import socket
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
PROFILE = HERE.parents[1] / "modules/blender-profile"
PORT = 19884


async def verify():
    with socket.socket() as test:
        test.bind(("127.0.0.1", PORT))
    env = dict(os.environ, BLENDER_USER_RESOURCES=str(PROFILE), BLENDER_USER_SCRIPTS=str(PROFILE / "scripts"),
               BLENDER_USER_CONFIG=str(PROFILE / "config"), BLENDER_MCP_DISABLE_TELEMETRY="1", PYTHONUTF8="1")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    proc = subprocess.Popen(["C:/Program Files/Blender Foundation/Blender 5.1/blender.exe",
                             "--factory-startup", "--disable-autoexec", "--offline-mode", "--addons",
                             "blender_mcp", "--python", str(HERE / "review_scene.py")], env=env, startupinfo=startup)
    try:
        for _ in range(50):
            await asyncio.sleep(1)
            if proc.poll() is not None:
                raise RuntimeError("Isolated Blender exited")
            try:
                with socket.create_connection(("127.0.0.1", PORT), timeout=1):
                    break
            except OSError:
                continue
        else:
            raise TimeoutError("Isolated Blender did not open the dedicated port")
        server = StdioServerParameters(command=sys.executable, args=["-B", "-m", "blender_mcp", "--port", str(PORT)],
                                       env={**env, "BLENDER_HOST": "127.0.0.1", "BLENDER_PORT": str(PORT)})
        async with stdio_client(server) as pipes, ClientSession(*pipes) as client:
            await client.initialize()
            reply = await asyncio.wait_for(client.call_tool("get_scene_info", {"query": "AGR_Review_Cube"}), 45)
            assert not reply.isError and "AGR_Review_Cube" in reply.content[0].text, reply.content
            print("isolated Blender verified", PORT, reply.content[0].text[:500])
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)

asyncio.run(verify())
