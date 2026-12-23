"""Offline tests for the web front door (portal/). No SAP system, no browser.

The runner is replaced by a fake, so these cover the service's own promises:
people see only their own jobs, runs never overlap, a sheet carrying passwords
is refused, and a restart never leaves a run falsely 'running'.
"""

from __future__ import annotations

import io
import re
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("flask")

from portal import create_app  # noqa: E402
from portal import store as st  # noqa: E402

from test_guided_run import row, write_sheet  # noqa: E402


def sheet_bytes(tmp_path, n=5, **kw) -> bytes:
    return write_sheet(tmp_path / "s.csv", [row(i, **kw) for i in range(1, n + 1)]).read_bytes()


def fake_runner_factory(log=None, delay=0.0, ok=True):
    def runner(input_csv, result_json, register, env=None, headed=False):
        if log is not None:
            log.append(("start", input_csv.parent.name))
        time.sleep(delay)
        report = input_csv.parent / "fake_report.csv"
        report.write_text("TestID,Login_Check\nTest1,Passed\n", encoding="utf-8")
        if log is not None:
            log.append(("end", input_csv.parent.name))
        if not ok:
            return {"ok": False, "error": "The run produced no report rows."}
        return {"ok": True, "collected": {"report": str(report), "rows": 1, "missing_count": 0},
                "summary": {"reading": "observations, not verdicts"}}
    return runner


@pytest.fixture
def make(tmp_path, monkeypatch):
    apps = []
    monkeypatch.setenv("FIORI_DEFAULT_TEST_PASSWORD", "x-shared-default")

    def build(**kw):
        kw.setdefault("runner", fake_runner_factory())
        kw.setdefault("credentials_check", lambda: True)
        kw.setdefault("start_worker", False)
        app = create_app(tmp_path / f"data{len(apps)}", secret="test", **kw)
        apps.append(app)
        return app
    return build


def csrf_of(client, headers=None) -> str:
    html = client.get("/", headers=headers or {}).get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def upload(client, data: bytes, name="sheet.csv", headers=None):
    return client.post("/analyse", data={"csrf": csrf_of(client, headers), "sheet": (io.BytesIO(data), name)},
                       content_type="multipart/form-data", headers=headers or {})


def job_id_from(response) -> str:
    return re.search(r"/jobs/([0-9a-f]+)/start", response.get_data(as_text=True)).group(1)


def start(client, job_id, headers=None):
    return client.post(f"/jobs/{job_id}/start", data={"csrf": csrf_of(client, headers)}, headers=headers or {})


class TestFlow:
    def test_upload_start_run_download(self, make, tmp_path):
        app = make()
        c = app.test_client()
        r = upload(c, sheet_bytes(tmp_path))
        assert r.status_code == 200 and "Start the run" in r.get_data(as_text=True)
        job_id = job_id_from(r)
        assert start(c, job_id).status_code == 302
        app.extensions["portal"]["worker"].run_pending()

        page = c.get(f"/jobs/{job_id}").get_data(as_text=True)
        assert "Finished" in page
        d = c.get(f"/jobs/{job_id}/download")
        assert d.status_code == 200 and b"Test1" in d.data

    def test_a_failed_run_says_so_and_offers_no_download(self, make, tmp_path):
        app = make(runner=fake_runner_factory(ok=False))
        c = app.test_client()
        job_id = job_id_from(upload(c, sheet_bytes(tmp_path)))
        start(c, job_id)
        app.extensions["portal"]["worker"].run_pending()
        assert "Did not complete" in c.get(f"/jobs/{job_id}").get_data(as_text=True)
        assert c.get(f"/jobs/{job_id}/download").status_code == 404

    def test_a_crashing_runner_does_not_kill_the_worker(self, make, tmp_path):
        def boom(*a):
            raise RuntimeError("secret detail")
        app = make(runner=boom)
        c = app.test_client()
        job_id = job_id_from(upload(c, sheet_bytes(tmp_path)))
        start(c, job_id)
        app.extensions["portal"]["worker"].run_pending()
        page = c.get(f"/jobs/{job_id}").get_data(as_text=True)
        assert "Did not complete" in page and "secret detail" not in page


class TestUploadValidation:
    def test_non_csv_is_refused(self, make, tmp_path):
        r = upload(make().test_client(), b"x", name="evil.exe")
        assert r.status_code == 400 and ".csv" in r.get_data(as_text=True)

    def test_no_file_is_refused(self, make):
        c = make().test_client()
        r = c.post("/analyse", data={"csrf": csrf_of(c)})
        assert r.status_code == 400

    def test_diagnostic_account_columns_are_refused_without_echoing_them(self, make, tmp_path):
        data = write_sheet(tmp_path / "p.csv", [row(1, **{"SuperUserPassword": "hunter2-xyz"})],
                           extra_columns=("SuperUserPassword",)).read_bytes()
        r = upload(make().test_client(), data)
        text = r.get_data(as_text=True)
        assert r.status_code == 400 and "diagnostic" in text and "hunter2-xyz" not in text

    def test_per_user_passwords_are_accepted_and_never_echoed(self, make, tmp_path, monkeypatch):
        monkeypatch.delenv("FIORI_DEFAULT_TEST_PASSWORD")
        data = write_sheet(tmp_path / "p.csv", [row(1, **{"Test Password": "hunter2-xyz"})],
                           extra_columns=("Test Password",)).read_bytes()
        r = upload(make().test_client(), data)
        text = r.get_data(as_text=True)
        assert r.status_code == 200 and "hunter2-xyz" not in text
        assert "carries credentials" not in text  # expected here, so not a warning

    def test_a_blank_password_column_names_the_users_without_one(self, make, tmp_path, monkeypatch):
        monkeypatch.delenv("FIORI_DEFAULT_TEST_PASSWORD")
        r = upload(make().test_client(), sheet_bytes(tmp_path))
        assert r.status_code == 400 and "TESTUSER1" in r.get_data(as_text=True)

    def test_passwords_over_an_unencrypted_network_connection_are_refused(self, make, tmp_path):
        data = write_sheet(tmp_path / "p.csv", [row(1, **{"Test Password": "pw"})],
                           extra_columns=("Test Password",)).read_bytes()
        c = make(auth="header:X-User").test_client()
        h = {"X-User": "a"}
        r = c.post("/analyse", data={"csrf": csrf_of(c, h), "sheet": (io.BytesIO(data), "a.csv")},
                   content_type="multipart/form-data", headers=h, environ_overrides={"REMOTE_ADDR": "10.1.2.3"})
        assert r.status_code == 400 and "not encrypted" in r.get_data(as_text=True)
        r = c.post("/analyse", data={"csrf": csrf_of(c, h), "sheet": (io.BytesIO(data), "a.csv")},
                   content_type="multipart/form-data", headers={**h, "X-Forwarded-Proto": "https"},
                   environ_overrides={"REMOTE_ADDR": "10.1.2.3"})
        assert r.status_code == 200

    def test_the_uploaded_sheet_is_deleted_when_the_run_ends(self, make, tmp_path):
        app = make()
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        start(c, j)
        app.extensions["portal"]["worker"].run_pending()
        assert not (app.extensions["portal"]["jobs_dir"] / j / "input.csv").exists()

    def test_cancelling_before_the_run_deletes_the_sheet(self, make, tmp_path):
        app = make()
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        c.post(f"/jobs/{j}/cancel", data={"csrf": csrf_of(c)})
        assert not (app.extensions["portal"]["jobs_dir"] / j / "input.csv").exists()

    def test_nothing_selected_is_refused(self, make, tmp_path):
        data = write_sheet(tmp_path / "n.csv", [row(1, run="N")]).read_bytes()
        r = upload(make().test_client(), data)
        assert r.status_code == 400 and "No row is selected" in r.get_data(as_text=True)

    def test_oversize_upload_is_rejected(self, make):
        c = make().test_client()
        r = c.post("/analyse", data={"csrf": csrf_of(c), "sheet": (io.BytesIO(b"a" * (6 * 1024 * 1024)), "a.csv")},
                   content_type="multipart/form-data")
        assert r.status_code == 413

    def test_a_filename_cannot_choose_where_the_file_lands(self, make, tmp_path):
        app = make()
        upload(app.test_client(), sheet_bytes(tmp_path), name="../../evil.csv")
        jobs = app.extensions["portal"]["jobs_dir"]
        assert not (jobs.parent.parent / "evil.csv").exists()
        assert not (jobs / "evil.csv").exists()

    def test_a_rejected_upload_leaves_no_files(self, make):
        app = make()
        upload(app.test_client(), b"not,a,sheet\n")
        assert list(app.extensions["portal"]["jobs_dir"].iterdir()) == []


class TestAccess:
    HDR = "X-Forwarded-User"

    def test_header_auth_requires_the_header(self, make):
        c = make(auth=f"header:{self.HDR}").test_client()
        assert c.get("/").status_code == 401

    def test_allow_list(self, make):
        c = make(auth=f"header:{self.HDR}", allowed_users={"alice"}).test_client()
        assert c.get("/", headers={self.HDR: "bob"}).status_code == 403
        assert c.get("/", headers={self.HDR: "ALICE"}).status_code == 200

    def test_another_users_job_looks_like_it_does_not_exist(self, make, tmp_path):
        app = make(auth=f"header:{self.HDR}")
        c = app.test_client()
        a = {self.HDR: "alice"}
        job_id = job_id_from(upload(c, sheet_bytes(tmp_path), headers=a))
        start(c, job_id, headers=a)
        app.extensions["portal"]["worker"].run_pending()
        b = {self.HDR: "bob"}
        for path in (f"/jobs/{job_id}", f"/jobs/{job_id}/download"):
            assert c.get(path, headers=b).status_code == 404
        assert c.post(f"/jobs/{job_id}/cancel", data={"csrf": csrf_of(c, b)}, headers=b).status_code == 404
        assert job_id not in c.get("/", headers=b).get_data(as_text=True)
        assert c.get(f"/jobs/{job_id}/download", headers=a).status_code == 200

    def test_odd_job_ids_are_not_found(self, make):
        c = make().test_client()
        for bad in ("..", "%2e%2e", "a-b", "x" * 5):
            assert c.get(f"/jobs/{bad}").status_code == 404

    def test_health_needs_no_sign_in_and_reveals_no_secret(self, make):
        c = make(auth=f"header:{self.HDR}").test_client()
        r = c.get("/health")
        assert r.status_code == 200 and r.get_json()["credentials_configured"] is True

    def test_bad_auth_setting_is_rejected(self, make):
        with pytest.raises(ValueError):
            make(auth="basic")


class TestCsrf:
    def test_post_without_a_token_is_refused(self, make, tmp_path):
        c = make().test_client()
        r = c.post("/analyse", data={"sheet": (io.BytesIO(sheet_bytes(tmp_path)), "a.csv")},
                   content_type="multipart/form-data")
        assert r.status_code == 400

    def test_a_wrong_token_is_refused(self, make):
        c = make().test_client()
        csrf_of(c)
        assert c.post("/jobs/abc/cancel", data={"csrf": "nope"}).status_code == 400


class TestQueue:
    def test_runs_never_overlap_and_go_in_order(self, make, tmp_path):
        log: list = []
        app = make(runner=fake_runner_factory(log, delay=0.05))
        c = app.test_client()
        ids = []
        for _ in range(3):
            j = job_id_from(upload(c, sheet_bytes(tmp_path)))
            start(c, j)
            ids.append(j)
            time.sleep(0.01)
        assert [app.extensions["portal"]["store"].queue_position(i) for i in ids] == [1, 2, 3]
        app.extensions["portal"]["worker"].run_pending()
        assert [e for e, _ in log] == ["start", "end"] * 3
        assert [j for e, j in log if e == "start"] == ids

    def test_a_user_cannot_queue_more_than_the_limit(self, make, tmp_path):
        app = make(max_queued=2)
        c = app.test_client()
        codes = []
        for _ in range(3):
            j = job_id_from(upload(c, sheet_bytes(tmp_path)))
            codes.append(start(c, j).status_code)
        assert codes == [302, 302, 429]

    def test_cancelling_a_queued_job_stops_it_running(self, make, tmp_path):
        log: list = []
        app = make(runner=fake_runner_factory(log))
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        start(c, j)
        c.post(f"/jobs/{j}/cancel", data={"csrf": csrf_of(c)})
        app.extensions["portal"]["worker"].run_pending()
        assert log == [] and "Cancelled" in c.get(f"/jobs/{j}").get_data(as_text=True)

    def test_starting_twice_queues_once(self, make, tmp_path):
        app = make()
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        start(c, j)
        start(c, j)
        assert app.extensions["portal"]["store"].counts() == {"queued": 1}

    def test_cancelling_a_running_job_kills_it_and_it_stays_cancelled(self, make, tmp_path):
        killed = []
        gate = threading.Event()

        class P:
            pid = 1
            def poll(self): return None

        def runner(input_csv, result_json, register, env=None, headed=False):
            register(P())
            gate.wait(2)
            return {"ok": False, "error": "killed"}

        import portal.worker as w
        orig = w.kill_tree
        w.kill_tree = lambda proc: (killed.append(proc), gate.set())
        try:
            app = make(runner=runner)
            c = app.test_client()
            j = job_id_from(upload(c, sheet_bytes(tmp_path)))
            start(c, j)
            t = threading.Thread(target=app.extensions["portal"]["worker"].run_pending)
            t.start()
            for _ in range(100):
                if app.extensions["portal"]["worker"]._procs:
                    break
                time.sleep(0.01)
            c.post(f"/jobs/{j}/cancel", data={"csrf": csrf_of(c)})
            t.join(3)
        finally:
            w.kill_tree = orig
        assert killed and "Cancelled" in c.get(f"/jobs/{j}").get_data(as_text=True)


class TestLifecycle:
    def test_a_restart_fails_runs_that_were_in_progress(self, make, tmp_path):
        app = make()
        s = app.extensions["portal"]["store"]
        j = s.create("local", {}, 1)
        s.transition(j, (st.DRAFT,), st.QUEUED)
        s.claim_next()
        again = create_app(app.extensions["portal"]["jobs_dir"].parent, secret="t",
                           credentials_check=lambda: True, start_worker=False)
        job = again.extensions["portal"]["store"].get(j)
        assert job["status"] == st.FAILED and "restarted" in job["error"]

    def test_old_jobs_and_their_files_are_purged_but_active_ones_are_not(self, make, tmp_path):
        app = make(retention_days=1)
        s, jobs = app.extensions["portal"]["store"], app.extensions["portal"]["jobs_dir"]
        old = s.create("local", {}, 1)
        active = s.create("local", {}, 1)
        s.transition(active, (st.DRAFT,), st.QUEUED)
        for j in (old, active):
            (jobs / j).mkdir()
            (jobs / j / "input.csv").write_text("x")
        s._db.execute("UPDATE jobs SET created=?", (time.time() - 5 * 86400,))
        assert app.extensions["portal"]["purge"]() == 1
        assert not (jobs / old).exists() and (jobs / active).exists()
        assert s.get(old) is None and s.get(active) is not None


class TestReadiness:
    def test_health_reports_whether_a_shared_account_exists(self, make):
        assert make(credentials_check=lambda: False).test_client().get("/health").get_json()[
            "credentials_configured"] is False


class TestTypedDiagnosticAccount:
    def start_with(self, c, job_id, **fields):
        return c.post(f"/jobs/{job_id}/start", data={"csrf": csrf_of(c), **fields})

    def test_a_typed_account_reaches_the_run_but_nothing_else(self, make, tmp_path):
        seen = {}
        base = fake_runner_factory()

        def runner(i, r, reg, env=None, headed=False):
            seen["env"] = env
            return base(i, r, reg)

        app = make(runner=runner, credentials_check=lambda: False)
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        assert self.start_with(c, j, super_user="DIAG1", super_password="s3cret-pw").status_code == 302
        app.extensions["portal"]["worker"].run_pending()
        assert seen["env"] == {"FIORI_SUPER_USER": "DIAG1", "FIORI_SUPER_PASSWORD": "s3cret-pw",
                               "FIORI_SCREENSHOT_DIR": ""}
        assert app.extensions["portal"]["worker"]._secrets == {}
        data = app.extensions["portal"]["jobs_dir"].parent
        for f in data.rglob("*"):
            if f.is_file():
                assert b"s3cret-pw" not in f.read_bytes()
        assert "s3cret-pw" not in c.get(f"/jobs/{j}").get_data(as_text=True)

    def test_without_a_shared_account_one_must_be_typed(self, make, tmp_path):
        app = make(credentials_check=lambda: False)
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        r = self.start_with(c, j)
        assert r.status_code == 400 and "no shared account" in r.get_data(as_text=True)
        assert app.extensions["portal"]["store"].counts() == {"draft": 1}

    def test_half_an_account_is_refused(self, make, tmp_path):
        c = make().test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        assert self.start_with(c, j, super_user="DIAG1").status_code == 400

    def test_blank_uses_the_shared_account(self, make, tmp_path):
        seen = {}
        base = fake_runner_factory()
        app = make(runner=lambda i, r, reg, env=None, headed=False: (seen.update(env=env), base(i, r, reg))[1])
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        self.start_with(c, j)
        app.extensions["portal"]["worker"].run_pending()
        assert seen["env"] == {"FIORI_SCREENSHOT_DIR": ""}   # nothing secret: the shared account is the server's

    def test_a_typed_password_is_refused_over_plain_http(self, make, tmp_path):
        app = make(auth="header:X-User")
        c = app.test_client()
        h = {"X-User": "a"}
        data = {"csrf": csrf_of(c, h), "sheet": (io.BytesIO(sheet_bytes(tmp_path)), "a.csv")}
        r = c.post("/analyse", data=data, content_type="multipart/form-data", headers=h,
                   environ_overrides={"REMOTE_ADDR": "10.1.2.3"})
        j = job_id_from(r)
        r = c.post(f"/jobs/{j}/start", data={"csrf": csrf_of(c, h), "super_user": "D", "super_password": "p"},
                   headers=h, environ_overrides={"REMOTE_ADDR": "10.1.2.3"})
        assert r.status_code == 400 and "not encrypted" in r.get_data(as_text=True)
        assert app.extensions["portal"]["worker"]._secrets == {}

    def test_cancelling_a_queued_job_forgets_its_account(self, make, tmp_path):
        app = make()
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        self.start_with(c, j, super_user="D", super_password="p")
        c.post(f"/jobs/{j}/cancel", data={"csrf": csrf_of(c)})
        assert app.extensions["portal"]["worker"]._secrets == {}


class TestBrowserChoice:
    def run_with(self, make, tmp_path, **fields):
        seen = {}
        base = fake_runner_factory()
        app = make(runner=lambda i, r, reg, env=None, headed=False: (seen.update(headed=headed), base(i, r, reg))[1])
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        c.post(f"/jobs/{j}/start", data={"csrf": csrf_of(c), **fields})
        app.extensions["portal"]["worker"].run_pending()
        return seen

    def test_default_is_headless(self, make, tmp_path):
        assert self.run_with(make, tmp_path)["headed"] is False

    def test_the_user_can_ask_to_watch(self, make, tmp_path):
        assert self.run_with(make, tmp_path, browser="show")["headed"] is True

    def test_the_plan_page_offers_both(self, make, tmp_path):
        c = make().test_client()
        page = upload(c, sheet_bytes(tmp_path)).get_data(as_text=True)
        assert 'value="show"' in page and 'value="hide"' in page


class TestResultReconciliation:
    def test_the_page_shows_found_of_asked_and_any_problem(self, make, tmp_path):
        base = fake_runner_factory()

        def runner(i, r, reg, env=None, headed=False):
            out = base(i, r, reg)
            out["analysis"] = {"rows_selected": 4}
            out["collected"]["rows"] = 3
            out["collected"]["problems"] = ["2 row(s) in the output folder were not part of this run and were left out."]
            return out

        app = make(runner=runner)
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        start(c, j)
        app.extensions["portal"]["worker"].run_pending()
        page = c.get(f"/jobs/{j}").get_data(as_text=True)
        assert "3 of 4 rows have a result" in page and "were left out" in page


class TestFailureReason:
    def test_a_failed_run_shows_the_last_lines_of_its_output(self, make, tmp_path):
        def runner(i, r, reg, env=None, headed=False):
            (i.parent / "run.log").write_text("collecting\nERROR something went wrong\n", encoding="utf-8")
            return {"ok": False, "error": "The run produced no report rows."}

        app = make(runner=runner)
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        start(c, j)
        app.extensions["portal"]["worker"].run_pending()
        page = c.get(f"/jobs/{j}").get_data(as_text=True)
        assert "ERROR something went wrong" in page and "Check the console" not in page

    def test_the_tail_is_short_and_bounded(self, tmp_path):
        from portal.worker import log_tail
        f = tmp_path / "run.log"
        f.write_text("\n".join(f"line {i} " + "x" * 1000 for i in range(100)), encoding="utf-8")
        out = log_tail(f).splitlines()
        assert len(out) == 25 and all(len(line) <= 300 for line in out) and out[-1].startswith("line 99")
        assert log_tail(tmp_path / "missing.log") == ""

    def test_the_trailing_json_summary_is_cut_so_the_real_output_shows(self, tmp_path):
        from portal.worker import log_tail
        f = tmp_path / "run.log"
        f.write_text("pytest said this\nERROR the real reason\n{\n  \"ok\": false,\n  \"rows\": 0\n}\n", encoding="utf-8")
        out = log_tail(f)
        assert "the real reason" in out and '"rows"' not in out


class TestScreenshotLocation:
    def run_with(self, make, tmp_path, **fields):
        seen = {}
        base = fake_runner_factory()
        app = make(runner=lambda i, r, reg, env=None, headed=False: (seen.update(env=env), base(i, r, reg))[1],
                   folder_check=fields.pop("checker", None))
        c = app.test_client()
        j = job_id_from(upload(c, sheet_bytes(tmp_path)))
        r = c.post(f"/jobs/{j}/start", data={"csrf": csrf_of(c), **fields})
        app.extensions["portal"]["worker"].run_pending()
        return r, seen, app

    def test_the_page_asks_local_or_shared_and_says_access_is_needed(self, make, tmp_path):
        c = make().test_client()
        page = upload(c, sheet_bytes(tmp_path)).get_data(as_text=True)
        assert 'value="local"' in page and 'value="shared"' in page
        assert "You must have access" in page

    def test_local_clears_any_shared_folder_from_the_environment(self, make, tmp_path):
        _, seen, _ = self.run_with(make, tmp_path, screenshots="local")
        assert seen["env"]["FIORI_SCREENSHOT_DIR"] == ""

    def test_shared_passes_the_path_to_the_run(self, make, tmp_path):
        r, seen, _ = self.run_with(make, tmp_path, screenshots="shared", shared_path=r"\\fs.example.net\team\shots",
                                   checker=lambda p, roots: "")
        assert r.status_code == 302
        assert seen["env"]["FIORI_SCREENSHOT_DIR"] == r"\\fs.example.net\team\shots"

    def test_a_folder_the_service_cannot_write_is_refused_before_the_run(self, make, tmp_path):
        r, seen, app = self.run_with(make, tmp_path, screenshots="shared", shared_path=r"\\fs.example.net\team",
                                     checker=lambda p, roots: "The service could not write to that folder.")
        assert r.status_code == 400 and "could not write" in r.get_data(as_text=True)
        assert seen == {} and app.extensions["portal"]["store"].counts() == {"draft": 1}

    def test_shared_with_no_path_is_refused(self, make, tmp_path):
        r, seen, _ = self.run_with(make, tmp_path, screenshots="shared", shared_path="  ")
        assert r.status_code == 400 and "Enter the shared folder path" in r.get_data(as_text=True)


class TestSharedFolderCheck:
    check = staticmethod(__import__("portal.app", fromlist=["x"]).shared_folder_problem)

    @pytest.mark.parametrize("path", ["", "relative/dir", "..\\x", "C:", "\\\\host", "D:\\a\\..\\b", "D:\\a|b"])
    def test_unusable_paths_are_explained(self, path):
        assert self.check(path)

    def test_a_writable_folder_passes_and_leaves_nothing_behind(self, tmp_path):
        target = tmp_path / "shots"
        assert self.check(str(target)) == ""
        assert target.is_dir() and list(target.iterdir()) == []

    def test_an_allowed_root_is_enforced(self, tmp_path):
        assert "not one this service" in self.check(str(tmp_path), (r"\\fs.example.net\team",))
        assert self.check(str(tmp_path), (str(tmp_path),)) == ""

    def test_an_unwritable_place_is_reported(self, tmp_path):
        blocker = tmp_path / "file.txt"
        blocker.write_text("x")
        assert "could not write" in self.check(str(blocker / "sub"))


class TestNavigation:
    def test_plan_and_result_pages_link_back_home(self, make, tmp_path):
        c = make().test_client()
        r = upload(c, sheet_bytes(tmp_path))
        assert "Back to home" in r.get_data(as_text=True)
        j = job_id_from(r)
        assert "Back to home" in c.get(f"/jobs/{j}").get_data(as_text=True)


class TestSample:
    def test_the_sample_sheet_downloads_and_matches_the_instructions(self, make):
        c = make().test_client()
        r = c.get("/sample.csv")
        assert r.status_code == 200 and b"Test Password" in r.data and b"TestRun" in r.data
        page = c.get("/").get_data(as_text=True)
        assert "sample sheet" in page and "Test Password" in page
        assert "Do not put any passwords" not in page


class TestHeaders:
    def test_security_headers_and_escaping(self, make):
        r = make().test_client().get("/")
        assert r.headers["X-Frame-Options"] == "DENY"
        assert "default-src 'self'" in r.headers["Content-Security-Policy"]
        assert r.headers["Cache-Control"] == "no-store"
