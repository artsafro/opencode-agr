"""Blender Lab for OpenCode. Only live scene tools may open the interactive application."""
import os, sys, subprocess, time, msvcrt, threading, json, re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from contextlib import contextmanager
from blmcp import main
from blmcp.tools_helpers import blender_cli,connection
from blmcp.tools import get_objects_summary as summary
from mcp.types import ToolAnnotations

LOCAL=Path(os.environ['LOCALAPPDATA'])
SHARED=LOCAL/'OpenCode-DCC'
sys.path.insert(0,str(SHARED/'python'))
import psutil
EXE=Path(os.environ['BLENDER_PATH']).resolve(strict=True)
HOST,PORT=connection.get_connection_params()
if HOST!='127.0.0.1' or PORT!=9877 or EXE.name.lower()!='blender.exe':
    raise ValueError('Expected local Blender 5.2 bridge')
LOCK=threading.Lock()
original=connection.send_code
register_summary=summary.register

def background(argv, **kwargs):
    if argv[1:2]!=["--background"]:raise ValueError("Unexpected Blender CLI invocation")
    return subprocess.run([*argv[:2],"--factory-startup","--disable-autoexec",*argv[2:]],
                          stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", **kwargs)

def status():
    """Check local interactive Blender 5.2 and port ownership without launching or touching a scene."""
    candidates=[]
    for p in psutil.process_iter(['pid','name']):
        if (p.info['name'] or '').lower()!='blender.exe':continue
        try:
            if Path(p.exe()).resolve()==EXE and not {'--background','-b'}.intersection(p.cmdline()[1:]):
                candidates.append(p.pid)
        except (psutil.NoSuchProcess,psutil.AccessDenied):continue
    for c in psutil.net_connections(kind='tcp4'):
        if c.status==psutil.CONN_LISTEN and c.laddr.port==PORT and c.laddr.ip in (HOST,"0.0.0.0"):
            return dict(state="ready" if c.pid in candidates and c.laddr.ip==HOST else "other_listener",
                        pid=c.pid,interactive=candidates)
    return dict(state="starting_or_addon_off" if candidates else "closed",interactive=candidates)

@contextmanager
def guard():
    with LOCK,(SHARED/"blender52.lock").open('a+b') as f:
        deadline=time.monotonic()+100
        while True:
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                break
            except OSError:
                if time.monotonic()>=deadline:raise TimeoutError('Blender launch lock busy')
                time.sleep(.3)
        try:yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)

BASE=Path(__file__).resolve().parents[1]
def active_job(project,job):
    if not all(re.fullmatch(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9_-]{0,63}",v) for v in (project,job)):
        raise ValueError("Provide the active project and job IDs")
    path=BASE/"projects"/project/"jobs"/job/"passport.json"
    if not path.is_file() or path.resolve()!=path or path.stat().st_nlink!=1:
        raise ValueError("Run workspace_begin for a real production task first")
    card=json.loads(path.read_text(encoding="utf8"))
    if card.get("phase") not in ("production","verified") or card.get("project")!=project or card.get("job")!=job:
        raise ValueError("Active project and job required")

def start_for_task(project: str,job: str)->dict:
    """Launch Blender only for an active job requiring a live Blender scene, never during status checks, inventory, archive or acceptance. Pass IDs from workspace_begin. Check scene identity after launch."""
    active_job(project,job)
    with guard():
        active_job(project,job)
        seen=status()
        if seen['state']=='ready':return seen
        if seen['state']=='other_listener':raise ConnectionError("Port 9877 belongs to another listener. No command sent.")
        if seen['state']=='closed':
            import pythoncom,win32com.client
            pythoncom.CoInitialize()
            try:
                # A desktop application must survive shutdown of the stdio server.
                wmi=win32com.client.GetObject("winmgmts:root/cimv2")
                proc=wmi.Get("Win32_Process")
                args=proc.Methods_("Create").InParameters.SpawnInstance_()
                args.Properties_("CommandLine").Value='"'+str(EXE)+'"'
                args.Properties_("CurrentDirectory").Value=str(EXE.parent)
                out=proc.ExecMethod_("Create",args)
                if int(out.Properties_("ReturnValue").Value)!=0:
                    raise RuntimeError("Windows could not start the installed Blender")
                info=dict(time=datetime.now().astimezone().isoformat(timespec="seconds"),contour=BASE.name,
                          project=project,job=job,pid=int(out.Properties_("ProcessId").Value),tool="blender_start_for_task")
                try:
                    with (SHARED/"blender-launches.jsonl").open("a",encoding="utf8") as log:
                        log.write(json.dumps(info,ensure_ascii=False)+"\n")
                except OSError:pass
            finally:
                pythoncom.CoUninitialize()
        deadline=time.monotonic()+(90 if seen["state"]=="closed" else 30)
        while time.monotonic()<deadline:
            time.sleep(.6)
            seen=status()
            if seen['state']=='ready':return seen
            if seen['state']=='other_listener':raise ConnectionError('Port 9877 conflict. No command sent.')

        raise TimeoutError("Blender is open but MCP on 127.0.0.1:9877 is not ready. Check the add-on. Do not start a duplicate.")

def live(code,strict_json):
    if status()["state"]!="ready":
        raise ConnectionError("Blender unavailable. No automatic launch for inspection. For a real live scene task, use blender_start_for_task with project and job.")
    # Never retry a command after send. It may already have modified the scene.
    return original(code,strict_json=strict_json)

def register(mcp):
    register_summary(mcp)
    mcp.tool(name="status",annotations=ToolAnnotations(title="Blender status without launch",readOnlyHint=True))(status)
    mcp.tool(name="start_for_task",annotations=ToolAnnotations(title="Open Blender for active job",readOnlyHint=False,destructiveHint=False))(start_for_task)

if __name__=="__main__":
    # File-only tools already hold the unwrapped send_code reference, for passive sync only.
    blender_cli.subprocess=SimpleNamespace(run=background,TimeoutExpired=subprocess.TimeoutExpired)
    connection.send_code=live
    summary.send_code=live
    summary.register=register
    raise SystemExit(main())

