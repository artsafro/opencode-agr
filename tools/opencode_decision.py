"""Bind an operator decision to the OpenCode message following a review sheet."""
import base64
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path


def export_session(session_id, root):
    if not re.fullmatch(r"ses_[A-Za-z0-9]+", session_id):
        raise ValueError("Invalid OpenCode session ID")
    cli = (Path(os.environ["LOCALAPPDATA"]) / "Programs/ai.opencode.desktop"
           / "resources/opencode-cli.exe")
    try:
        exported = subprocess.run(
            [str(cli), "session", "export", session_id], cwd=root, check=True,
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=30,
        )
        return json.loads(exported.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("Cannot read the OpenCode session from the local desktop service") from exc


def verify_stage_reply(session_id, quote, data, job, root):
    """Require the actual result and its question in the user's immediately preceding turn."""
    session = export_session(session_id, root)
    info = session["info"]
    if (info["id"] != session_id or info.get("parentID")
            or Path(info["location"]["directory"]).resolve() != root.resolve()):
        raise ValueError("The reply belongs to a different OpenCode session or project")

    dialogue = [m for m in session["messages"] if m["type"] in {"user", "assistant", "synthetic", "shell"}]
    users = [i for i, m in enumerate(dialogue) if m["type"] == "user"]
    if len(users) < 2 or not quote.strip():
        raise ValueError("Expected the latest verbatim user reply in the OpenCode session")
    first, last = users[-2:]
    reply = dialogue[last]
    if reply.get("text") != quote:
        raise ValueError("Expected the latest verbatim user reply in the OpenCode session")
    if reply.get("files", []) != []:
        raise ValueError("Expected a plain-text reply without attachments in the OpenCode session")
    turn = dialogue[first + 1:last]
    mismatch = "Expected one exact outstanding sheet with its inline PNG and question in the OpenCode session"
    if not turn or any(m["type"] != "assistant" for m in turn) or turn[-1].get("finish") != "stop":
        raise ValueError(mismatch)
    prompt = [line for p in turn[-1]["content"] if p["type"] == "text"
              for line in p["text"].splitlines() if line.startswith("AGR_STAGE_SHEET_SHA256:")]
    if prompt != [f"AGR_STAGE_SHEET_SHA256: {data['sha256']}"]:
        raise ValueError(mismatch)

    def sheet_calls(messages):
        return [p for m in messages if m["type"] == "assistant" for p in m["content"]
                if p["type"] == "tool" and p["name"] == "agrpilot_stage_sheet"]

    calls = sheet_calls(turn)
    if len(calls) != 1 or sheet_calls(dialogue[last + 1:]):
        raise ValueError(mismatch)
    for p in (p for m in turn for p in m["content"]):
        if p["type"] == "tool" and p is not calls[0] and any(
            item["type"] == "file" and item["mime"].startswith("image/")
            for item in p["state"].get("content", [])
        ):
            raise ValueError(mismatch)
    state = calls[0]["state"]
    if (state["status"] != "completed" or state["input"].get("job") != job
            or state["input"].get("stage") != data["requested_stage"]):
        raise ValueError(mismatch)
    content = state["content"]
    texts = [p["text"] for p in content if p["type"] == "text"]
    images = [p["uri"] for p in content if p["type"] == "file" and p["mime"] == "image/png"]
    prefix = "data:image/png;base64,"
    if len(content) != 2 or len(texts) != 1 or len(images) != 1 or not images[0].startswith(prefix):
        raise ValueError(mismatch)
    try:
        matches = (json.loads(texts[0]) == data
                   and hashlib.sha256(base64.b64decode(images[0][len(prefix):], validate=True)).hexdigest()
                   == data["sha256"])
    except ValueError as exc:
        raise ValueError(mismatch) from exc
    if not matches:
        raise ValueError(mismatch)
    return reply["text"]


def verify_chat_decision(session_id, quote, image_path, root):
    session = export_session(session_id, root)
    info = session["info"]
    if info["id"] != session_id or Path(info["location"]["directory"]).resolve() != root.resolve():
        raise ValueError("The OpenCode session belongs to a different project")

    sheet = image_path.resolve()
    previous = None
    matches = []
    for message in session["messages"]:
        if message["type"] == "user" and message.get("text") == quote and previous:
            if previous["type"] == "assistant" and previous.get("finish") == "stop":
                for part in previous.get("content", []):
                    if part.get("type") != "text":
                        continue
                    images = re.findall(r"!\[[^\]]*\]\(([^)\n]+)\)", part["text"])
                    if any((root / target.strip("<>")).resolve() == sheet for target in images):
                        matches.append(message["id"])
                        break
        if message["type"] in {"assistant", "user"}:
            previous = message
    if len(matches) != 1:
        raise ValueError("Expected one exact operator reply to the displayed review sheet")
    return matches[0]
