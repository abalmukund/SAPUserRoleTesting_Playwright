"""Runs queued jobs one at a time on a single background thread.

One at a time is deliberate: every job drives the same SAP launchpad with the
same shared accounts and writes into the same Output folder, so two overlapping
jobs would sign each other out and mix their report parts.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from . import store as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GUIDED = PROJECT_ROOT / "scripts" / "guided_run.py"

# runner(input_csv, result_json, register, env) -> guided_run's JSON outcome.
# `env` carries per-run credentials the user typed in; it is None otherwise.
Runner = Callable[..., dict]


def subprocess_runner(input_csv: Path, result_json: Path, register, env=None, headed: bool = False) -> dict:
    command = [sys.executable, str(GUIDED), "run", "--input", str(input_csv),
               "--no-prompt", "--result-json", str(result_json)]
    if headed:
        command += ["--headed", "--slowmo", "200"]
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    # The run's console output goes to a file next to the job, so a failed run can
    # say why. It holds test output only: no credential is ever printed.
    with (result_json.parent / "run.log").open("wb") as log:
        proc = subprocess.Popen(command, cwd=PROJECT_ROOT, env={**os.environ, **(env or {})},
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **kwargs)
        register(proc)
        proc.wait()
    try:
        return json.loads(result_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": False, "error": "The run ended without producing a result."}


def log_tail(path: Path, lines: int = 25, width: int = 300) -> str:
    """The last lines of a run's own output, for the failure message.

    The file ends with guided_run's JSON summary, which only repeats the failure
    in a form nobody can read; it is cut off so the lines before it (the test
    run's actual output) are the ones shown.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    raw = text.splitlines()
    for index in range(len(raw) - 1, -1, -1):
        if raw[index].rstrip() == "{":      # start of the trailing JSON document
            raw = raw[:index]
            break
    kept = [line.rstrip()[:width] for line in raw if line.strip()]
    return "\n".join(kept[-lines:])


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop the run and everything it started (browsers, worker processes)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.call(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()


class Worker:
    def __init__(self, store: st.Store, jobs_dir: Path, runner: Runner):
        self.store, self.jobs_dir, self.runner = store, jobs_dir, runner
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._procs: dict[str, subprocess.Popen] = {}
        # Diagnostic accounts typed in by users, keyed by job. Memory only:
        # never written to the database, a file or a log, and dropped when the
        # job ends, is cancelled, or the service restarts.
        self._secrets: dict[str, dict[str, str]] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="portal-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def hold_credentials(self, job_id: str, super_user: str, super_password: str) -> None:
        with self._lock:
            self._secrets[job_id] = {"FIORI_SUPER_USER": super_user, "FIORI_SUPER_PASSWORD": super_password}

    def drop_credentials(self, job_id: str) -> None:
        with self._lock:
            self._secrets.pop(job_id, None)

    def notify(self) -> None:
        self._wake.set()

    def cancel_running(self, job_id: str) -> bool:
        with self._lock:
            proc = self._procs.get(job_id)
        if proc is None:
            return False
        # Mark first so the worker, on seeing the process die, does not overwrite it.
        self.store.transition(job_id, (st.RUNNING,), st.CANCELLED, error="Cancelled by the user.")
        kill_tree(proc)
        return True

    def run_pending(self) -> None:
        """Drain the queue (the loop body; tests call it directly)."""
        while not self._stop.is_set():
            job = self.store.claim_next()
            if job is None:
                return
            self._execute(job)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.run_pending()
            self._wake.wait(timeout=5)
            self._wake.clear()

    def _execute(self, job: dict) -> None:
        job_dir = self.jobs_dir / job["id"]
        job_id = job["id"]

        def register(proc):
            with self._lock:
                self._procs[job_id] = proc

        with self._lock:
            env = dict(self._secrets.get(job_id) or {})
        # Where screenshots go. A blank value is set on purpose so "Local" wins
        # over any shared folder written in .env.
        env["FIORI_SCREENSHOT_DIR"] = job.get("screenshot_dir") or ""
        try:
            outcome = self.runner(job_dir / "input.csv", job_dir / "outcome.json", register, env,
                                  headed=bool(job.get("headed")))
        except Exception as exc:  # a crashed runner must not kill the worker
            outcome = {"ok": False, "error": f"The run could not be started ({type(exc).__name__})."}
        finally:
            with self._lock:
                self._procs.pop(job_id, None)
                self._secrets.pop(job_id, None)
            # The uploaded sheet may carry test-user passwords: it is needed
            # only while the run reads it, so remove it the moment the run ends.
            (job_dir / "input.csv").unlink(missing_ok=True)

        report = ((outcome.get("collected") or {}).get("report")) if isinstance(outcome, dict) else None
        if outcome.get("ok") and report and Path(report).is_file():
            shutil.copyfile(report, job_dir / "result.csv")
            logs = outcome.get("su53_logs") or {}
            if logs.get("zip") and Path(logs["zip"]).is_file():
                shutil.copyfile(logs["zip"], job_dir / "su53_logs.zip")
            self.store.transition(job_id, (st.RUNNING,), st.DONE,
                                  summary={**(outcome.get("summary") or {}),
                                           "rows_collected": (outcome.get("collected") or {}).get("rows"),
                                           "rows_asked": (outcome.get("analysis") or {}).get("rows_selected"),
                                           "problems": (outcome.get("collected") or {}).get("problems", []),
                                           "su53_users": (outcome.get("su53_logs") or {}).get("users", []),
                                           "missing": (outcome.get("collected") or {}).get("missing_count", 0)})
        else:
            reason = str(outcome.get("error") or "The run did not produce a result.")
            tail = log_tail(job_dir / "run.log")
            if tail:
                reason += "\n\nLast lines of the run's output:\n" + tail
            self.store.transition(job_id, (st.RUNNING,), st.FAILED, error=reason)
