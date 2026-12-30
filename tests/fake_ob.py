"""A fake `ob`. Its behaviour comes from `<FAKE_OB>/behaviour.json`; calls go to `calls.jsonl`."""

import json
import os
import signal
import sys
import time
from pathlib import Path

folder = Path(sys.argv[1])
args = sys.argv[2:]
behaviour = json.loads((folder / "behaviour.json").read_text())
with (folder / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps({"args": args, "env": dict(os.environ)}) + "\n")

config = Path(os.environ["XDG_CONFIG_HOME"]) / "obsidian-headless"
command = args[0]
if command == "login":
    config.mkdir(parents=True, exist_ok=True)
    (config / "auth_token").write_text("fake-session-token")
elif command == "sync-setup":
    (folder / "set-up").touch()
elif command == "sync-config":
    if not (folder / "set-up").exists():
        print("No sync configuration found", file=sys.stderr)
        sys.exit(3)
elif command == "sync" and "--continuous" in args:
    for line in behaviour.get("output", []):
        print(line, flush=True)
    if (code := behaviour.get("exit")) is not None:
        sys.exit(code)
    if behaviour.get("ignore_term"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    print("ready", flush=True)
    time.sleep(60)
sys.exit(behaviour.get("fail", {}).get(command, 0))
