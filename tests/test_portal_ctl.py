"""portal_ctl: background start/stop. No real server is started."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import portal_ctl as ctl  # noqa: E402


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(ctl, "DATA", tmp_path)
    monkeypatch.setattr(ctl, "PID_FILE", tmp_path / "portal.pid")
    monkeypatch.setattr(ctl, "LOG_FILE", tmp_path / "portal.log")


def test_start_is_a_no_op_when_already_running(monkeypatch):
    monkeypatch.setattr(ctl, "healthy", lambda port: True)
    monkeypatch.setattr(ctl.subprocess, "Popen", lambda *a, **k: pytest.fail("started a second server"))
    assert ctl.start([]) == 0


def test_start_detaches_from_the_console_and_records_the_pid(monkeypatch):
    seen = {}

    class P:
        pid = 4242
        def poll(self): return None

    monkeypatch.setattr(ctl, "healthy", lambda port, _s=iter([False, True]): next(_s))
    monkeypatch.setattr(ctl.time, "sleep", lambda s: None)
    monkeypatch.setattr(ctl.subprocess, "Popen", lambda cmd, **k: (seen.update(cmd=cmd, **k), P())[1])

    assert ctl.start(["--port", "8099"]) == 0
    assert "serve_portal.py" in seen["cmd"][1] and seen["cmd"][-2:] == ["--port", "8099"]
    assert seen["stdin"] == ctl.subprocess.DEVNULL
    if sys.platform == "win32":
        assert seen["creationflags"] & ctl.subprocess.CREATE_NO_WINDOW
        # DETACHED_PROCESS gave the server no console, and runs started from it then
        # produced nothing; pythonw.exe did the same.
        assert not seen["creationflags"] & ctl.subprocess.DETACHED_PROCESS
        assert not seen["cmd"][0].lower().endswith("pythonw.exe")
    assert ctl.PID_FILE.read_text() == "4242"


def test_a_server_that_dies_is_reported_not_waited_for(monkeypatch):
    class P:
        pid = 1
        def poll(self): return 1

    monkeypatch.setattr(ctl, "healthy", lambda port: False)
    monkeypatch.setattr(ctl.subprocess, "Popen", lambda *a, **k: P())
    assert ctl.start([]) == 1


def test_stop_only_touches_the_recorded_process(monkeypatch):
    killed = []
    ctl.PID_FILE.write_text("777")
    monkeypatch.setattr(ctl.subprocess, "call", lambda cmd, **k: killed.append(cmd) or 0)
    monkeypatch.setattr(ctl.os, "kill", lambda pid, sig: killed.append(pid))
    assert ctl.stop() == 0
    assert any("777" in str(k) or k == 777 for k in killed)
    assert not ctl.PID_FILE.exists()


def test_stop_without_a_pid_file_does_nothing(monkeypatch):
    monkeypatch.setattr(ctl.subprocess, "call", lambda *a, **k: pytest.fail("killed something"))
    assert ctl.stop() == 1


def test_no_command_prints_help():
    assert ctl.main([]) == 2
