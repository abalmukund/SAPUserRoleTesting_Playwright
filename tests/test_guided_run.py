"""Offline tests for scripts/guided_run.py. No SAP system, no browser.

The script sits between a chat front-end and the suite, so two properties matter
more than any single recommendation:

  * it never receives, prints or forwards a credential, and
  * a recommendation never claims a speed-up the partitioning cannot deliver.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import guided_run as gr  # noqa: E402
from fiori.cases import RoleCase  # noqa: E402
from fiori.result_csv import RESULT_COLUMNS  # noqa: E402

HEADER = [
    "TestID", "TestRun", "Test User ID", "Business role", "System", "Client",
    "URL", "Fiori App ID", "Fiori App Name", "SearchAppName",
]


def write_sheet(path: Path, rows: list[dict], extra_columns: tuple[str, ...] = ()) -> Path:
    header = [*HEADER, *extra_columns]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        for row in rows:
            writer.writerow({col: row.get(col, "") for col in header})
    return path


def row(n: int, user: str = "TESTUSER1", run: str = "Y", **extra) -> dict:
    return {
        "TestID": f"Test{n}", "TestRun": run, "Test User ID": user,
        "Business role": "Example Role", "System": "S4", "Client": "200",
        "URL": "https://sap.example.net:8011/sap/bc/ui2/flp",
        "Fiori App ID": f"F{1000 + n}", "Fiori App Name": f"Example App {n}",
        "SearchAppName": f"Example App {n}", **extra,
    }


def cases(counts: dict[str, int]) -> list[RoleCase]:
    out, n = [], 0
    for user, count in counts.items():
        for _ in range(count):
            n += 1
            out.append(RoleCase(test_id=f"Test{n}", user=user, url="https://sap.example.net", test_run="Y"))
    return out


# ------------------------------------------------------------- recommendation


class TestRecommend:
    def test_no_selected_rows_is_none(self):
        assert gr.recommend([])["mode"] == "none"

    def test_a_small_run_is_sequential_whatever_the_users(self):
        plan = gr.recommend(cases({"A": 5, "B": 5, "C": 5, "D": 5}))

        assert plan["mode"] == "sequential"

    def test_balanced_users_recommend_parallel(self):
        plan = gr.recommend(cases({f"U{i}": 100 for i in range(8)}))

        assert plan["mode"] == "parallel"
        assert 2 <= plan["workers"] <= gr.MAX_WORKERS

    def test_it_chooses_the_fewest_workers_that_get_close_to_the_best(self):
        """Four equal users cannot go faster than four workers, so not eight."""
        plan = gr.recommend(cases({f"U{i}": 100 for i in range(4)}))

        assert plan["workers"] == 4

    def test_the_estimate_is_the_slowest_worker_not_an_average(self):
        plan = gr.recommend(cases({f"U{i}": 100 for i in range(4)}), seconds_per_row=60)

        assert plan["estimate_hours"] == pytest.approx(100 * 60 / 3600, abs=0.01)

    def test_a_dominant_user_rules_parallel_out(self):
        """One user is a floor: workers beyond the first would sit idle."""
        plan = gr.recommend(cases({"BIG": 300, "A": 20, "B": 20}))

        assert plan["mode"] == "batches"
        assert any("floor" in line for line in plan["why"])

    def test_one_user_cannot_be_split(self):
        plan = gr.recommend(cases({"ONLY": 400}))

        assert plan["mode"] == "batches"
        assert any("One test user" in line for line in plan["why"])

    def test_the_floor_is_stated_when_parallel_is_recommended(self):
        plan = gr.recommend(cases({f"U{i}": 100 for i in range(6)}))

        assert any("never split" in line for line in plan["why"])

    def test_batches_cover_every_row(self):
        plan = gr.recommend(cases({"ONLY": 450}))

        assert plan["batches"] * plan["batch_size"] >= 450
        assert (plan["batches"] - 1) * plan["batch_size"] < 450

    def test_a_slower_system_gets_smaller_batches(self):
        fast = gr.recommend(cases({"ONLY": 400}), seconds_per_row=30)
        slow = gr.recommend(cases({"ONLY": 400}), seconds_per_row=240)

        assert slow["batch_size"] < fast["batch_size"]
        assert gr.MIN_BATCH <= slow["batch_size"] <= gr.MAX_BATCH


# ------------------------------------------------------------------- analysis


class TestAnalyse:
    def test_a_missing_file_is_a_clear_error(self, tmp_path):
        result = gr.analyse_input(tmp_path / "nope.csv")

        assert result["ok"] is False
        assert "not found" in result["error"]

    def test_it_counts_selected_rows_and_users(self, tmp_path):
        sheet = write_sheet(tmp_path / "in.csv", [
            row(1, "A"), row(2, "A"), row(3, "B"), row(4, "B", run="N"), row(5, "C", run=""),
        ])

        result = gr.analyse_input(sheet)

        assert result["ok"]
        assert (result["rows_total"], result["rows_selected"], result["users"]) == (5, 3, 2)

    def test_held_back_rows_are_not_planned(self, tmp_path):
        sheet = write_sheet(tmp_path / "in.csv", [row(1, run="N"), row(2, run="N")])

        result = gr.analyse_input(sheet)

        assert result["plan"]["mode"] == "none"

    def test_duplicate_test_ids_are_refused_with_the_loaders_row_number(self, tmp_path):
        """They key the result sheet, so the loader rejects them outright."""
        sheet = write_sheet(tmp_path / "in.csv", [row(1), {**row(2), "TestID": "Test1"}])

        result = gr.analyse_input(sheet)

        assert result["ok"] is False
        assert "already used on row 2" in result["error"]

    def test_a_sheet_carrying_passwords_is_warned_about(self, tmp_path):
        sheet = write_sheet(
            tmp_path / "in.csv", [row(1, **{"Test Password": "x"})], extra_columns=("Test Password",)
        )

        result = gr.analyse_input(sheet)

        assert any("carries credentials" in w for w in result["warnings"])

    def test_the_warning_never_repeats_the_value(self, tmp_path):
        sheet = write_sheet(
            tmp_path / "in.csv",
            [row(1, **{"Test Password": "hunter2-do-not-echo"})],
            extra_columns=("Test Password",),
        )

        assert "hunter2-do-not-echo" not in json.dumps(gr.analyse_input(sheet))

    def test_a_clean_sheet_has_no_warnings(self, tmp_path):
        sheet = write_sheet(tmp_path / "in.csv", [row(1), row(2)])

        assert gr.analyse_input(sheet)["warnings"] == []


# ----------------------------------------------------------------- the command


class TestBuildCommand:
    def test_auto_follows_the_plan(self):
        plan = {"mode": "parallel", "workers": 5}

        assert gr.build_command(plan)[-3:] == ["parallel", "--workers", "5"]

    def test_batches_carry_their_size(self):
        plan = {"mode": "batches", "batch_size": 60}

        assert gr.build_command(plan)[-3:] == ["batches", "--size", "60"]

    def test_sequential_has_no_extra_arguments(self):
        assert gr.build_command({"mode": "sequential"})[-1] == "sequential"

    def test_an_explicit_mode_beats_the_recommendation(self):
        command = gr.build_command({"mode": "parallel", "workers": 5}, "batches", size=25)

        assert command[-3:] == ["batches", "--size", "25"]

    def test_an_explicit_worker_count_beats_the_recommendation(self):
        command = gr.build_command({"mode": "parallel", "workers": 5}, workers=3)

        assert command[-1] == "3"


# --------------------------------------------------------------------- results


def write_part(directory: Path, name: str, test_ids: list[str], status: str = "Passed") -> Path:
    path = directory / name
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(RESULT_COLUMNS))
        writer.writeheader()
        for test_id in test_ids:
            writer.writerow({**{c: "" for c in RESULT_COLUMNS}, "TestID": test_id,
                             **{c: status for c in gr.OBSERVATIONS}})
    return path


class TestReconcile:
    """The result must describe the rows asked for -- no more, no fewer, for the right users."""

    def test_rows_from_another_run_in_the_folder_are_left_out(self, tmp_path):
        write_part(tmp_path, "UserRole_Result_20260101-090000.csv", ["Test1", "Test2", "Test3", "Test4"])
        write_part(tmp_path, "UserRole_Result_w1_20260101-090500.csv", [f"Test{i}" for i in range(50, 56)])

        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1", "Test2", "Test3", "Test4"])

        assert result["rows"] == 4 and result["unexpected_count"] == 6
        assert any("not part of this run" in p for p in result["problems"])

    def test_the_final_sheet_holds_only_the_requested_rows(self, tmp_path):
        write_part(tmp_path, "UserRole_Result_20260101-090000.csv", ["Test1", "Test2", "Test9"])
        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1", "Test2"])
        text = Path(result["report"]).read_text(encoding="utf-8-sig")
        assert "Test9" not in text and "Test1" in text

    def test_a_row_reporting_a_different_user_is_flagged(self, tmp_path):
        part = write_part(tmp_path, "UserRole_Result_20260101-090000.csv", ["Test1", "Test2"])
        rows = list(csv.DictReader(part.open(encoding="utf-8-sig")))
        rows[1]["Test User ID"] = "SOMEONEELSE"
        rows[0]["Test User ID"] = "testuser1"  # case differences are not a mismatch
        with part.open("w", encoding="utf-8-sig", newline="") as h:
            w = csv.DictWriter(h, fieldnames=list(RESULT_COLUMNS)); w.writeheader(); w.writerows(rows)

        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1", "Test2"],
                                    users={"Test1": "TESTUSER1", "Test2": "TESTUSER2"})

        assert result["wrong_user_count"] == 1
        assert any("different test user" in p for p in result["problems"])

    def test_a_clean_run_has_no_problems(self, tmp_path):
        write_part(tmp_path, "UserRole_Result_20260101-090000.csv", ["Test1", "Test2"])
        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1", "Test2"], users={})
        assert result["problems"] == [] and result["unexpected_count"] == 0 and result["missing_count"] == 0


class TestCollect:
    def test_parts_merge_into_one_sheet_in_natural_order(self, tmp_path):
        write_part(tmp_path, "UserRole_Result_w1_20260101-090000.csv", ["Test10", "Test2"])
        write_part(tmp_path, "UserRole_Result_w2_20260101-090000.csv", ["Test1"])

        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1", "Test2", "Test10"])
        with open(result["report"], encoding="utf-8-sig", newline="") as handle:
            ids = [r["TestID"] for r in csv.DictReader(handle)]

        assert ids == ["Test1", "Test2", "Test10"]

    def test_rows_that_never_ran_are_named(self, tmp_path):
        write_part(tmp_path, "UserRole_Result_a.csv", ["Test1"])

        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1", "Test2", "Test3"])

        assert result["missing_first"] == ["Test2", "Test3"]
        assert result["missing_count"] == 2

    def test_a_rerun_batch_keeps_the_later_row(self, tmp_path):
        import os

        old = write_part(tmp_path, "UserRole_Result_old.csv", ["Test1"], status="Failed")
        os.utime(old, (1_000_000, 1_000_000))
        write_part(tmp_path, "UserRole_Result_new.csv", ["Test1"], status="Passed")

        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1"])
        with open(result["report"], encoding="utf-8-sig", newline="") as handle:
            kept = next(csv.DictReader(handle))

        assert kept["Login_Check"] == "Passed"
        assert any("more than one part" in p for p in result["problems"])

    def test_only_reports_written_during_this_run_are_collected(self, tmp_path):
        import os

        stale = write_part(tmp_path, "UserRole_Result_yesterday.csv", ["Test9"])
        os.utime(stale, (1_000_000, 1_000_000))
        write_part(tmp_path, "UserRole_Result_today.csv", ["Test1"])

        result = gr.collect_reports(tmp_path, 2_000_000, "S1", ["Test1"])

        assert result["parts"] == ["UserRole_Result_today.csv"]

    def test_a_previous_final_sheet_is_not_swallowed(self, tmp_path):
        write_part(tmp_path, f"{gr.FINAL_PREFIX}EARLIER.csv", ["Test7"])
        write_part(tmp_path, "UserRole_Result_a.csv", ["Test1"])

        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1"])

        assert result["parts"] == ["UserRole_Result_a.csv"]

    def test_a_file_with_foreign_columns_is_skipped_and_reported(self, tmp_path):
        (tmp_path / "UserRole_Result_odd.csv").write_text("TestID,Surprise\nTest1,x\n", encoding="utf-8")

        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1"])

        assert result["rows"] == 0 and result["report"] == ""
        assert any("unrecognised" in p for p in result["problems"])

    def test_nothing_collected_writes_no_file(self, tmp_path):
        result = gr.collect_reports(tmp_path, 0, "S1", ["Test1"])

        assert result["report"] == ""
        assert not list(tmp_path.glob(f"{gr.FINAL_PREFIX}*"))


class TestSummarise:
    def test_it_counts_each_observation(self, tmp_path):
        write_part(tmp_path, "r.csv", ["Test1", "Test2"], status="Passed")

        result = gr.summarise_report(tmp_path / "r.csv")

        assert result["rows"] == 2
        assert result["counts"]["Login_Check"] == {"Passed": 2}
        assert set(result["counts"]) == set(gr.OBSERVATIONS)

    def test_failed_rows_are_listed_in_natural_order(self, tmp_path):
        write_part(tmp_path, "r.csv", ["Test10", "Test2"], status="Failed")

        result = gr.summarise_report(tmp_path / "r.csv")

        assert result["first_failing_test_ids"] == ["Test2", "Test10"]

    def test_it_says_these_are_observations(self, tmp_path):
        write_part(tmp_path, "r.csv", ["Test1"], status="Failed")

        assert "not verdicts" in gr.summarise_report(tmp_path / "r.csv")["reading"]

    def test_a_missing_report_is_a_clear_error(self, tmp_path):
        assert gr.summarise_report(tmp_path / "gone.csv")["ok"] is False

    def test_every_observation_is_a_real_report_column(self):
        assert set(gr.OBSERVATIONS) <= set(RESULT_COLUMNS)


# ---------------------------------------------------------------------- run


class TestRun:
    def args(self, sheet, **over):
        base = dict(input=str(sheet), mode="auto", workers=0, size=0, seconds_per_row=gr.SECONDS_PER_ROW,
                    new_console=False, dry_run=False, result_json="", no_prompt=False)
        return type("Args", (), {**base, **over})

    def test_a_dry_run_launches_nothing(self, tmp_path, monkeypatch):
        sheet = write_sheet(tmp_path / "in.csv", [row(i) for i in range(1, 6)])
        monkeypatch.setattr(gr.subprocess, "call", lambda *a, **k: pytest.fail("launched a process"))

        result = gr.run(self.args(sheet, dry_run=True))

        assert result["dry_run"] is True
        assert result["command"] == ["run.py", "sequential"]

    def test_nothing_selected_is_refused_before_launching(self, tmp_path, monkeypatch):
        sheet = write_sheet(tmp_path / "in.csv", [row(1, run="N")])
        monkeypatch.setattr(gr.subprocess, "call", lambda *a, **k: pytest.fail("launched a process"))

        result = gr.run(self.args(sheet))

        assert result["ok"] is False and "TestRun" in result["error"]

    def test_the_child_is_told_to_prompt_and_given_the_sheet_but_no_secret(self, tmp_path, monkeypatch):
        """The line this design holds: the launcher passes no credential."""
        monkeypatch.setattr(gr, "PROJECT_ROOT", tmp_path)
        (tmp_path / "Output").mkdir()
        sheet = write_sheet(tmp_path / "in.csv", [row(i) for i in range(1, 6)])
        seen = {}

        def fake_call(command, cwd=None, env=None, creationflags=0, stdin=None):
            seen.update(command=command, env=env)
            write_part(tmp_path / "Output", "UserRole_Result_20260101-090000.csv", [f"Test{i}" for i in range(1, 6)])
            return 1

        monkeypatch.setattr(gr.subprocess, "call", fake_call)
        for name in ("FIORI_DEFAULT_TEST_PASSWORD", "FIORI_SUPER_USER", "FIORI_SUPER_PASSWORD"):
            monkeypatch.delenv(name, raising=False)

        result = gr.run(self.args(sheet))

        assert seen["env"]["FIORI_PROMPT"] == "1"
        assert seen["env"]["FIORI_INPUT_FILE"] == str(sheet.resolve())
        for name in ("FIORI_DEFAULT_TEST_PASSWORD", "FIORI_SUPER_USER", "FIORI_SUPER_PASSWORD"):
            assert name not in seen["env"]
        assert not any("password" in part.lower() for part in seen["command"])
        assert result["ok"] and result["collected"]["rows"] == 5
        assert result["child_exit_code"] == 1  # non-zero is normal; rows are the measure

    def test_unattended_never_prompts_and_closes_stdin(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gr, "PROJECT_ROOT", tmp_path)
        (tmp_path / "Output").mkdir()
        sheet = write_sheet(tmp_path / "in.csv", [row(i) for i in range(1, 6)])
        seen = {}

        def fake_call(command, cwd=None, env=None, creationflags=0, stdin=None):
            seen.update(env=env, stdin=stdin)
            write_part(tmp_path / "Output", "UserRole_Result_20260101-090000.csv", [f"Test{i}" for i in range(1, 6)])
            return 0

        monkeypatch.setattr(gr.subprocess, "call", fake_call)

        gr.run(self.args(sheet, no_prompt=True))

        assert seen["env"]["FIORI_PROMPT"] == "0"
        assert seen["stdin"] == gr.subprocess.DEVNULL

    def test_headed_sets_pytest_options_and_never_runs_parallel(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gr, "PROJECT_ROOT", tmp_path)
        (tmp_path / "Output").mkdir()
        sheet = write_sheet(tmp_path / "in.csv", [row(i, user=f"TESTUSER{i % 12}") for i in range(1, 400)])
        seen = {}

        def fake_call(command, cwd=None, env=None, creationflags=0, stdin=None):
            seen.update(command=command, env=env)
            return 0

        monkeypatch.setattr(gr.subprocess, "call", fake_call)
        monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
        assert gr.analyse_input(sheet)["plan"]["mode"] == "parallel"

        result = gr.run(self.args(sheet, headed=True, slowmo=200))

        assert "parallel" not in seen["command"]
        assert seen["env"]["PYTEST_ADDOPTS"] == "--headed --slowmo 200"
        assert result["headed"] is True and "one row at a time" in result["note"]

    def test_headless_leaves_pytest_options_alone(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gr, "PROJECT_ROOT", tmp_path)
        (tmp_path / "Output").mkdir()
        sheet = write_sheet(tmp_path / "in.csv", [row(i) for i in range(1, 6)])
        seen = {}
        monkeypatch.setattr(gr.subprocess, "call", lambda c, cwd=None, env=None, **k: seen.update(env=env) or 0)
        monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
        gr.run(self.args(sheet))
        assert "PYTEST_ADDOPTS" not in seen["env"]

    def test_a_run_that_writes_nothing_is_reported_as_failed(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gr, "PROJECT_ROOT", tmp_path)
        (tmp_path / "Output").mkdir()
        sheet = write_sheet(tmp_path / "in.csv", [row(i) for i in range(1, 6)])
        monkeypatch.setattr(gr.subprocess, "call", lambda *a, **k: 2)

        result = gr.run(self.args(sheet))

        assert result["ok"] is False and "no report rows" in result["error"]


class TestPreflight:
    def test_it_reports_presence_and_never_a_value(self, monkeypatch):
        monkeypatch.setenv("FIORI_SUPER_PASSWORD", "hunter2-do-not-echo")
        monkeypatch.setenv("FIORI_DEFAULT_TEST_PASSWORD", "also-secret-value")

        text = json.dumps(gr.preflight())

        assert "hunter2-do-not-echo" not in text
        assert "also-secret-value" not in text
        assert json.loads(text)["checks"]["credentials_in_environment"]["FIORI_SUPER_PASSWORD"] is True

    def test_a_missing_credential_is_reported_as_false(self, monkeypatch):
        monkeypatch.delenv("FIORI_SUPER_PASSWORD", raising=False)

        checks = gr.preflight()["checks"]["credentials_in_environment"]

        assert checks["FIORI_SUPER_PASSWORD"] is False


class TestCommandLine:
    def test_analyse_prints_one_json_document(self, tmp_path, capsys):
        sheet = write_sheet(tmp_path / "in.csv", [row(1), row(2)])

        code = gr.main(["analyse", "--input", str(sheet)])

        assert code == 0
        assert json.loads(capsys.readouterr().out)["rows_selected"] == 2

    def test_an_error_exits_non_zero_but_is_still_json(self, tmp_path, capsys):
        code = gr.main(["analyse", "--input", str(tmp_path / "missing.csv")])

        assert code == 1
        assert json.loads(capsys.readouterr().out)["ok"] is False

    def test_result_json_is_also_written_to_the_given_path(self, tmp_path, capsys):
        sheet = write_sheet(tmp_path / "in.csv", [row(1)])
        out = tmp_path / "result.json"

        gr.main(["run", "--input", str(sheet), "--dry-run", "--result-json", str(out)])

        assert json.loads(out.read_text(encoding="utf-8"))["dry_run"] is True
