"""The Flask application: upload, review the plan, start, watch, download."""

from __future__ import annotations

import hmac
import os
import secrets
import shutil
import sys
import time
from pathlib import Path

from flask import (Flask, abort, g, redirect, render_template, request, send_file,
                   session, url_for)

from . import store as st
from .worker import GUIDED, PROJECT_ROOT, Worker, subprocess_runner

sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(GUIDED.parent))
import guided_run  # noqa: E402
from fiori import credentials as creds  # noqa: E402
from fiori.cases import load_cases  # noqa: E402

# The diagnostic account is always central. Test-user passwords come from the
# sheet's "Test Password" column (users differ); a shared default is optional.
CENTRAL = (creds.SUPER_USER_ENV, creds.SUPER_PASSWORD_ENV)
MAX_UPLOAD = 5 * 1024 * 1024


def shared_folder_problem(raw: str, allowed_roots: tuple[str, ...] = (), timeout: float = 10.0) -> str:
    """Why `raw` cannot be used as the screenshot folder, or '' if it can.

    It must be an absolute Windows path (a share like \\\\server\\share\\folder, or a
    drive path) and this service must be able to write to it right now: the run
    writes with the account the service runs as, so "you have access" is checked
    here rather than discovered after hours of running.
    """
    import re
    import threading

    path = raw.strip().strip('"')
    if not path:
        return "Enter the shared folder path, or choose Local."
    if len(path) > 240 or re.search(r"[\x00-\x1f<>|*?\"]", path):
        return "That path has characters that cannot be used in a folder name."
    if not (re.match(r"^\\\\[^\\/]+[\\/][^\\/]+", path) or re.match(r"^[A-Za-z]:[\\/]", path)):
        return ("Use a full path, such as \\\\server\\share\\folder or D:\\folder. "
                "A relative path is not accepted.")
    if ".." in re.split(r"[\\/]", path):
        return "The path may not contain '..'."
    if allowed_roots and not any(path.lower().startswith(root.lower()) for root in allowed_roots):
        return "That location is not one this service is allowed to write to."

    outcome: list[str] = []

    def probe() -> None:
        try:
            target = Path(path)
            target.mkdir(parents=True, exist_ok=True)
            marker = target / f".write-probe-{secrets.token_hex(4)}.tmp"
            marker.write_bytes(b"ok")
            marker.unlink()
            outcome.append("")
        except OSError as exc:
            outcome.append(f"{type(exc).__name__}")

    worker_thread = threading.Thread(target=probe, daemon=True)
    worker_thread.start()
    worker_thread.join(timeout)
    if not outcome:
        return "The folder did not answer in time. Check the network location and your access."
    if outcome[0]:
        return (f"The service could not write to that folder ({outcome[0]}). Check the path and "
                "that you have access to it: the run uses your Windows account.")
    return ""


def central_credentials_present() -> bool:
    return all(os.environ.get(name) for name in CENTRAL)


def create_app(data_dir: Path | str, *, auth: str = "none", allowed_users: set[str] | None = None,
               secret: str | None = None, runner=None, max_queued: int = 3,
               retention_days: int = 14, credentials_check=central_credentials_present,
               start_worker: bool = True, require_https_for_passwords: bool = True,
               shared_roots: tuple[str, ...] = (), folder_check=None) -> Flask:
    """auth: 'none' (loopback testing) or 'header:<Name>' (behind a trusted proxy)."""
    data = Path(data_dir)
    jobs_dir = data / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)

    app = Flask(__name__)
    app.config.update(SECRET_KEY=secret or secrets.token_hex(32), MAX_CONTENT_LENGTH=MAX_UPLOAD,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
    store = st.Store(data / "portal.db")
    store.fail_interrupted()
    worker = Worker(store, jobs_dir, runner or subprocess_runner)
    app.extensions["portal"] = {"store": store, "worker": worker, "jobs_dir": jobs_dir}

    header = auth.split(":", 1)[1] if auth.startswith("header:") else None
    if auth != "none" and not header:
        raise ValueError("auth must be 'none' or 'header:<Header-Name>'")

    def purge() -> int:
        removed = 0
        for job_id in store.expired(time.time() - retention_days * 86400, time.time() - 86400):
            shutil.rmtree(jobs_dir / job_id, ignore_errors=True)
            store.delete(job_id)
            removed += 1
        return removed

    app.extensions["portal"]["purge"] = purge
    purge()

    # ------------------------------------------------------------ identity / csrf
    @app.before_request
    def identify():
        if request.endpoint in ("health", "static"):
            return None
        owner = (request.headers.get(header, "").strip() if header else "local")
        if not owner or len(owner) > 200:
            abort(401)
        if allowed_users is not None and owner.lower() not in {u.lower() for u in allowed_users}:
            abort(403)
        g.owner = owner.lower()
        if request.method == "POST":
            sent = request.form.get("csrf", "")
            if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
                abort(400)

    @app.template_filter("timestamp")
    def timestamp(value):
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))

    @app.context_processor
    def inject():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        return {"csrf": session["csrf"], "owner": getattr(g, "owner", "")}

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def secure_request() -> bool:
        if not require_https_for_passwords or request.is_secure:
            return True
        if header and request.headers.get("X-Forwarded-Proto", "").lower() == "https":
            return True
        return request.remote_addr in ("127.0.0.1", "::1") and not request.headers.get("X-Forwarded-For")

    def mine(job_id: str) -> dict:
        job = store.get(job_id) if job_id.isalnum() else None
        if job is None or job["owner"] != g.owner:
            abort(404)  # not 403: do not reveal that someone else's job exists
        return job

    def ready_message() -> str | None:
        return None  # the diagnostic account can be typed in per run; checked at Start

    def shared_account() -> bool:
        return bool(credentials_check())

    def render_plan(job: dict, problem: str | None = None, status: int = 200):
        target = jobs_dir / job["id"] / "input.csv"
        a = guided_run.analyse_input(target, warn_about_credentials=False)
        return render_template("plan.html", job_id=job["id"], a=a, plan=job["plan"], problem=problem,
                               shared=shared_account()), status

    # --------------------------------------------------------------------- routes
    @app.get("/health")
    def health():
        return {"ok": True, "jobs": store.counts(), "credentials_configured": shared_account()}

    @app.get("/")
    def index():
        jobs = store.for_owner(g.owner)
        for j in jobs:
            j["position"] = store.queue_position(j["id"])
        return render_template("index.html", jobs=jobs, problem=ready_message())

    @app.get("/sample.csv")
    def sample():
        from flask import Response
        text = ("TestID,TestRun,Test User ID,Test Password,Business role,System,Client,URL,"
                "Fiori App ID,Fiori App Name,SearchAppName\r\n"
                "Test1,Y,TESTUSER1,<password for TESTUSER1>,Example Role,EXA,200,"
                "https://sap.example.net:8011/sap/bc/ui2/flp,F0001,Example App,Example App\r\n"
                "Test2,Y,TESTUSER2,<password for TESTUSER2>,Example Role,EXA,200,"
                "https://sap.example.net:8011/sap/bc/ui2/flp,F0002,Another App,Another App\r\n")
        return Response(text, mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=UserRole_Input.sample.csv"})

    @app.post("/analyse")
    def analyse():
        upload = request.files.get("sheet")
        if upload is None or not upload.filename:
            return render_template("index.html", jobs=store.for_owner(g.owner),
                                   problem="Please choose your input sheet first."), 400
        if not upload.filename.lower().endswith(".csv"):
            return render_template("index.html", jobs=store.for_owner(g.owner),
                                   problem="The input sheet must be a .csv file."), 400
        scratch = jobs_dir / f"_new-{secrets.token_hex(8)}"
        scratch.mkdir()
        target = scratch / "input.csv"
        upload.save(target)
        analysis = guided_run.analyse_input(target, warn_about_credentials=False)
        problems: list[str] = []
        if not analysis.get("ok"):
            problems.append(str(analysis.get("error") or "The sheet could not be read."))
        else:
            cases = load_cases(target)
            carried = creds.sheet_sources(cases)
            if creds.SUPER_USER in carried or creds.SUPER_PASSWORD in carried:
                problems.append("This sheet contains diagnostic-account columns (SuperUserID / "
                                "SuperUserPassword). Remove them: the service holds that account.")
            selected = [c for c in cases if c.should_run]
            if creds.TEST_PASSWORD in carried and not secure_request():
                problems.append("This sheet has test-user passwords, but this connection is not "
                                "encrypted (https). Ask the service owner to enable https.")
            if not os.environ.get(creds.TEST_PASSWORD_ENV):
                lacking = sorted({c.user for c in selected if not c.password})
                if lacking:
                    problems.append("The 'Test Password' column is empty for: "
                                    + ", ".join(lacking[:8]) + (" ..." if len(lacking) > 8 else "")
                                    + ". Fill it in and upload again.")
            if analysis["plan"]["mode"] == "none":
                problems.append("No row is selected. Set TestRun to Y on the rows you want to run.")
        if problems:
            shutil.rmtree(scratch, ignore_errors=True)
            return render_template("index.html", jobs=store.for_owner(g.owner), problem=" ".join(problems)), 400
        job_id = store.create(g.owner, analysis["plan"], analysis["rows_selected"])
        scratch.rename(jobs_dir / job_id)
        return render_template("plan.html", job_id=job_id, a=analysis, plan=analysis["plan"],
                               problem=None, shared=shared_account())

    @app.post("/jobs/<job_id>/start")
    def start(job_id):
        job = mine(job_id)
        if job["status"] != st.DRAFT:
            return redirect(url_for("show", job_id=job_id))
        user = request.form.get("super_user", "").strip()
        password = request.form.get("super_password", "")
        typed = bool(user or password)
        if typed and not (user and password):
            return render_plan(job, "Enter both the diagnostic user ID and its password, or leave both blank.", 400)
        if typed and not secure_request():
            return render_plan(job, "This connection is not encrypted (https), so a password cannot be "
                                    "sent. Ask the service owner to enable https.", 400)
        if not typed and not shared_account():
            return render_plan(job, "Enter the diagnostic user ID and password for this run: the service "
                                    "has no shared account.", 400)
        if store.count_active(g.owner) >= max_queued:
            return render_template("job.html", job=job, position=0,
                                   problem=f"You already have {max_queued} runs waiting or running. "
                                           "Please wait for one to finish."), 429
        shots = ""
        if request.form.get("screenshots") == "shared":
            shots = request.form.get("shared_path", "").strip().strip('"')
            why = (folder_check or shared_folder_problem)(shots, shared_roots)
            if why:
                return render_plan(job, why, 400)
        if request.form.get("browser") == "show":
            store.transition(job_id, (st.DRAFT,), st.DRAFT, headed=1)
        store.transition(job_id, (st.DRAFT,), st.DRAFT, screenshot_dir=shots)
        if typed:
            worker.hold_credentials(job_id, user, password)
        if not store.transition(job_id, (st.DRAFT,), st.QUEUED):
            worker.drop_credentials(job_id)
            return redirect(url_for("show", job_id=job_id))
        worker.notify()
        return redirect(url_for("show", job_id=job_id))

    @app.get("/jobs/<job_id>")
    def show(job_id):
        job = mine(job_id)
        return render_template("job.html", job=job, position=store.queue_position(job_id),
                               busy=store.is_running(), problem=None)

    @app.post("/jobs/<job_id>/cancel")
    def cancel(job_id):
        job = mine(job_id)
        if job["status"] in (st.DRAFT, st.QUEUED):
            if store.transition(job_id, (st.DRAFT, st.QUEUED), st.CANCELLED, error="Cancelled by the user."):
                (jobs_dir / job_id / "input.csv").unlink(missing_ok=True)  # may hold passwords
                worker.drop_credentials(job_id)
        elif job["status"] == st.RUNNING:
            worker.cancel_running(job_id)
        return redirect(url_for("show", job_id=job_id))

    @app.get("/jobs/<job_id>/download")
    def download(job_id):
        job = mine(job_id)
        path = jobs_dir / job["id"] / "result.csv"
        if job["status"] != st.DONE or not path.is_file():
            abort(404)
        return send_file(path, as_attachment=True, download_name=f"UserRole_Result_{job['id']}.csv",
                         mimetype="text/csv")

    @app.get("/jobs/<job_id>/su53-logs")
    def download_su53(job_id):
        job = mine(job_id)
        path = jobs_dir / job["id"] / "su53_logs.zip"
        if job["status"] != st.DONE or not path.is_file():
            abort(404)
        return send_file(path, as_attachment=True, download_name=f"SU53_logs_{job['id']}.zip",
                         mimetype="application/zip")

    if start_worker:
        worker.start()
    return app
