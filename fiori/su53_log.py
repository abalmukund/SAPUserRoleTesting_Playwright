"""Keep the SU53 log for every user who is denied with return code 4.

SU53 holds only a user's most recent failed check, and it ages out, so the one
moment its text can be kept is right after the row that produced it. Nothing is
written for a row without such a failure: a log of "nothing was denied" is noise.

Per run, per user, two files under `<screenshot folder>/su53_logs/<run id>/`:

    SU53_<user>.csv   one line per failing row with the return code (4 by default)
    SU53_<user>.txt   the full SU53 screen text behind each of those rows

`FIORI_SU53_LOG_CODES` (default 4) says which return codes qualify. Only failures
that decide the verdict count -- the shell objects the launchpad checks on every
navigation are ignored, as they are for the `Authorisation check` column.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path

DEFAULT_CODES = (4,)
CSV_COLUMNS = (
    "Logged_At", "Run_ID", "TestID", "Test User ID", "Fiori App ID", "Fiori App Name",
    "SU53 Timestamp", "Return Code", "Authorization Object", "All Objects",
    "Result", "Window Start", "Window End",
)


def qualifying_rows(result, codes=DEFAULT_CODES) -> list[dict]:
    """The significant failing rows whose return code is one of `codes`."""
    wanted = set(codes)
    return [row for row in (result.significant_failing_rows or []) if row.get("return_code") in wanted]


def safe_name(user: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", (user or "").strip())
    return cleaned.strip("._") or "unknown"


class Su53LogWriter:
    def __init__(self, base: Path, run_id: str, codes=DEFAULT_CODES):
        self.directory = Path(base) / "su53_logs" / run_id
        self.run_id = run_id
        self.codes = tuple(codes)

    def record(self, case, result) -> Path | None:
        """Append this case's qualifying rows. Returns the CSV path, or None if nothing qualified."""
        rows = qualifying_rows(result, self.codes)
        if not rows:
            return None
        self.directory.mkdir(parents=True, exist_ok=True)
        stem = self.directory / f"SU53_{safe_name(case.user)}"
        window = result.window_checked or ("", "")
        logged_at = datetime.now().isoformat(timespec="seconds")

        csv_path = stem.with_suffix(".csv")
        new_file = not csv_path.exists()
        with csv_path.open("a", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
            if new_file:
                writer.writeheader()
            for row in rows:
                writer.writerow({
                    "Logged_At": logged_at, "Run_ID": self.run_id, "TestID": case.test_id,
                    "Test User ID": case.user, "Fiori App ID": case.app_id,
                    "Fiori App Name": case.app_name or case.target,
                    "SU53 Timestamp": row.get("timestamp", ""),
                    "Return Code": row.get("return_code", ""),
                    "Authorization Object": row.get("object", ""),
                    "All Objects": " ".join(row.get("objects") or []),
                    "Result": " | ".join(row.get("result_lines") or []),
                    "Window Start": window[0], "Window End": window[1],
                })

        with stem.with_suffix(".txt").open("a", encoding="utf-8") as handle:
            handle.write(
                f"===== {case.test_id} | {case.user} | {case.app_id} {case.app_name or case.target} | "
                f"logged {logged_at} | window {window[0]} to {window[1]} =====\n"
                f"{result.screen_text}\n\n"
            )
        return csv_path
