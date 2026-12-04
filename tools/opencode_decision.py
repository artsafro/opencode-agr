"""Bind an operator decision to the OpenCode message following a review sheet."""
import json
import os
from pathlib import Path
import re
import subprocess


def verify_chat_decision(session_id, quote, image_path, root):
    if not re.fullmatch(r"ses_[A-Za-z0-9]+", session_id):
        raise ValueError("Invalid OpenCode session ID")
    cli = (Path(os.environ["LOCALAPPDATA"]) / "Programs/ai.opencode.desktop"
           / "resources/opencode-cli.exe")
    exported = subprocess.run(
        [str(cli), "session", "export", session_id], cwd=root, check=True,
        capture_output=True, encoding="utf-8", timeout=30,
    )
    session = json.loads(exported.stdout)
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
