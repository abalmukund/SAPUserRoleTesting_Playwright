"""Start, stop or check the portal in the background, so closing a window can't stop it.

    python scripts/portal_ctl.py start      # detached, no console window
    python scripts/portal_ctl.py status
    python scripts/portal_ctl.py stop

It keeps running after you close the command window or terminal. It does NOT
survive logging off or a reboot: for that, use scripts/install_portal_service.ps1.
Output goes to portal_data/portal.log. Extra arguments after `start` are passed
to serve_portal.py (for example `--port 8081`).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("FIORI_WEB_DATA", ROOT / "portal_data"))
PID_FILE = DATA / "portal.pid"
LOG_FILE = DATA / "portal.log"


def _port(args: list[str]) -> int:
    return int(args[args.index("--port") + 1]) if "--port" in args else 8080


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
            return bool(json.load(r).get("ok"))
    except Exception:
        return False


def start(args: list[str]) -> int:
    port = _port(args)
    if healthy(port):
        print(f"Already running: http://127.0.0.1:{port}")
        return 0
    DATA.mkdir(parents=True, exist_ok=True)
    # Not pythonw.exe and not DETACHED_PROCESS: with no console at all, the runs the
    # portal starts (pytest, in a console-less child) wrote nothing and produced no
    # report. CREATE_NO_WINDOW gives the server a hidden console of its own, which its
    # children inherit, so nothing flashes on screen and closing your window does
    # not reach it.
    interpreter = sys.executable
    if os.name == "nt" and Path(interpreter).name.lower() == "pythonw.exe":
        interpreter = str(Path(interpreter).with_name("python.exe"))
    flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if os.name == "nt" else 0
    log = open(LOG_FILE, "ab")
    proc = subprocess.Popen([interpreter, str(ROOT / "scripts" / "serve_portal.py"), *args],
                            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            creationflags=flags, start_new_session=(os.name != "nt"))
    PID_FILE.write_text(str(proc.pid), encoding="ascii")
    for _ in range(30):
        if healthy(port):
            print(f"Started: http://127.0.0.1:{port}  (log: {LOG_FILE})")
            return 0
        if proc.poll() is not None:
            break
        time.sleep(1)
    print(f"It did not come up. See {LOG_FILE}", file=sys.stderr)
    return 1


def stop() -> int:
    try:
        pid = int(PID_FILE.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        print("No portal started by this script was found (no pid file).")
        return 1
    # Only the process this script started: the pid file is the record of that.
    if os.name == "nt":
        subprocess.call(["taskkill", "/PID", str(pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    PID_FILE.unlink(missing_ok=True)
    print("Stopped.")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    if command == "start":
        return start(rest)
    if command == "stop":
        return stop()
    if command == "status":
        port = _port(rest)
        print("running" if healthy(port) else "not running", f"(port {port})")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
