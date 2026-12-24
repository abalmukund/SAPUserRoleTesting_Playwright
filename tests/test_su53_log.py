"""SU53 logs are kept only for users denied with return code 4."""
import csv
import os
import time
import zipfile
from types import SimpleNamespace

from fiori.su53_log import Su53LogWriter, qualifying_rows, safe_name
from scripts import guided_run


def _result(rows, text="SU53 screen"):
    return SimpleNamespace(significant_failing_rows=rows, window_checked=("10:00", "10:05"), screen_text=text)


def _case(user="TESTUSER"):
    return SimpleNamespace(test_id="T1", user=user, app_id="F0001", app_name="App", target="App")


def _row(code, obj="S_TCODE"):
    return {"timestamp": "10:01", "return_code": code, "object": obj, "objects": [obj], "result_lines": ["x"]}


def test_only_return_code_4_qualifies():
    rows = qualifying_rows(_result([_row(4), _row(12), _row(0)]))
    assert [r["return_code"] for r in rows] == [4]


def test_codes_are_configurable():
    assert len(qualifying_rows(_result([_row(4), _row(12)]), (4, 12))) == 2


def test_nothing_written_without_a_code_4(tmp_path):
    writer = Su53LogWriter(tmp_path, "run1")
    assert writer.record(_case(), _result([_row(12)])) is None
    assert not (tmp_path / "su53_logs").exists()


def test_csv_header_once_and_text_appended(tmp_path):
    writer = Su53LogWriter(tmp_path, "run1")
    writer.record(_case(), _result([_row(4)], "first"))
    path = writer.record(_case(), _result([_row(4, "S_X")], "second"))
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [r["Authorization Object"] for r in rows] == ["S_TCODE", "S_X"]
    text = path.with_suffix(".txt").read_text(encoding="utf-8")
    assert "first" in text and "second" in text


def test_user_name_is_sanitised(tmp_path):
    assert safe_name("../evil user") == "evil_user"
    assert safe_name("") == "unknown"
    path = Su53LogWriter(tmp_path, "r").record(_case("../x/y"), _result([_row(4)]))
    assert path.parent == tmp_path / "su53_logs" / "r"


def test_zip_contains_only_recent_logs(tmp_path):
    shared = tmp_path / "shared"
    old = Su53LogWriter(shared, "old").record(_case("OLDUSER"), _result([_row(4)]))
    for f in (old, old.with_suffix(".txt")):
        os.utime(f, (1, 1))
    since = time.time() - 1
    Su53LogWriter(shared, "new").record(_case("NEWUSER"), _result([_row(4)]))
    info = guided_run.collect_su53_logs([shared, tmp_path / "missing"], since, "s1", tmp_path / "out")
    assert info["users"] == ["NEWUSER"] and info["files"] == 2
    with zipfile.ZipFile(info["zip"]) as archive:
        assert all("NEWUSER" in n for n in archive.namelist())


def test_no_zip_when_no_logs(tmp_path):
    info = guided_run.collect_su53_logs([tmp_path], 0, "s1", tmp_path / "out")
    assert info == {"zip": "", "files": 0, "users": [], "published": ""}
    assert not (tmp_path / "out").exists()


def test_zip_is_also_published_to_the_chosen_folder(tmp_path):
    shared = tmp_path / "shared"
    Su53LogWriter(shared, "r").record(_case("U1"), _result([_row(4)]))
    info = guided_run.collect_su53_logs([shared], 0, "s1", tmp_path / "out", publish_to=shared)
    assert info["published"] == str(shared / "su53_logs" / "SU53_logs_s1.zip")
    assert (shared / "su53_logs" / "SU53_logs_s1.zip").is_file()
    assert (tmp_path / "out" / "SU53_logs_s1.zip").is_file()


def test_result_sheet_has_a_log_file_column(tmp_path):
    from fiori.result_csv import RESULT_COLUMNS, ResultRow, ResultWriter

    assert RESULT_COLUMNS[-1] == "SU53 Log File"
    writer = ResultWriter(tmp_path / "r.csv", screenshot_base="//srv/share/shots", screenshot_dir=tmp_path / "shots")
    log = writer.screenshot_dir / "su53_logs" / "run" / "SU53_U1.csv"
    assert writer.cite_path(log) == "//srv/share/shots/su53_logs/run/SU53_U1.csv"
    row = ResultRow(test_id="T1", user="U1", su53_log="x")
    assert row.to_csv_dict()["SU53 Log File"] == "x"
