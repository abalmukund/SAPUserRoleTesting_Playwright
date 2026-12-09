"""Stop a running campaign, leaving its finished work intact.

    python scripts/stop_campaign.py

**You do not have to run this before closing the laptop.** The report is
appended per case, so whatever has finished is already on disk whichever way the
run ends; an abrupt shutdown costs at most the cases that were mid-flight, and
`resume_campaign.py` will pick those up again. This script just makes the stop
tidy and tells you where things stand.

What it stops, in this order:

1. the `run_parallel.py` parent, so it cannot react to its children dying by
   printing alarming summaries,
2. the eight `pytest` workers,
3. any Playwright Chromium left behind -- the browsers outlive a killed pytest,
   and eight stray browsers hold a lot of memory.

A worker killed between cases loses nothing. A worker killed *during* a case
loses that one case: its row is never written (rows are appended only once a
case completes, so there are no half-rows), and its evidence folder is left
incomplete. Both are redone on resume.
"""

from __future__ import annotations

import argparse
import csv
import glob
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fiori.config import CONFIG, PROJECT_ROOT  # noqa: E402

# Matched against the full command line, so this cannot stop an unrelated
# python -- including the one running this script.
CAMPAIGN_PATTERN = "run_parallel|run_batches|test_user_role_authorization"


def _powershell(script: str) -> str:
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=120,
        )
        return (done.stdout or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"ERROR {exc}"


def _campaign_processes() -> list[tuple[int, str]]:
    out = _powershell(
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        f"Where-Object {{ $_.CommandLine -match '{CAMPAIGN_PATTERN}' }} | "
        "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
    )
    found: list[tuple[int, str]] = []
    for line in out.splitlines():
        pid, _, command = line.partition("|")
        if pid.strip().isdigit():
            found.append((int(pid), command.strip()))
    return found


def _stop(pids: list[int]) -> None:
    if not pids:
        return
    listed = ",".join(str(pid) for pid in pids)
    _powershell(
        f"@({listed}) | ForEach-Object {{ "
        "Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }"
    )


def _progress() -> None:
    """Where the run got to, read from the reports themselves."""
    parts = sorted(glob.glob(str(PROJECT_ROOT / "Output" / "UserRole_Result_w*_*.csv")))
    if not parts:
        print("\nNo worker reports found yet.")
        return

    total = 0
    print("\nFinished rows, by report:")
    for part in parts:
        try:
            with open(part, newline="", encoding="utf-8-sig") as handle:
                count = sum(1 for _ in csv.DictReader(handle))
        except OSError:
            continue
        total += count
        print(f"  {Path(part).name:44} {count:>5}")
    print(f"  {'total':44} {total:>5}")

    try:
        from fiori.cases import load_cases

        selected = [case for case in load_cases(CONFIG.input_file) if case.should_run]
        print(f"\n{total} of {len(selected)} selected row(s) done "
              f"({total / max(len(selected), 1) * 100:.1f}%)")
    except Exception:
        pass

    print("\nTo carry on later:  python scripts/resume_campaign.py")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="list what would be stopped and exit"
    )
    args = parser.parse_args()

    if sys.platform != "win32":  # pragma: no cover
        print("This script stops processes through PowerShell; it is Windows-only.")
        print("Elsewhere: pkill -f run_parallel ; pkill -f test_user_role_authorization")
        return 2

    processes = _campaign_processes()
    if not processes:
        print("No campaign processes are running.")
        _progress()
        return 0

    parents = [pid for pid, command in processes if "run_parallel" in command or "run_batches" in command]
    workers = [pid for pid, command in processes if pid not in parents]

    print(f"Found {len(processes)} campaign process(es):")
    for pid, command in processes:
        role = "parent" if pid in parents else "worker"
        print(f"  {role:6} pid {pid:>7}  {command[:72]}")

    if args.dry_run:
        print("\n--dry-run: nothing stopped.")
        return 0

    # Parent first, so it does not interpret its children's deaths as failures
    # and print a misleading summary.
    _stop(parents)
    _stop(workers)

    browsers = _powershell(
        "Get-Process chrome -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Path -like '*ms-playwright*' } | "
        "ForEach-Object { $_.Id }"
    )
    browser_pids = [int(line) for line in browsers.splitlines() if line.strip().isdigit()]
    if browser_pids:
        _stop(browser_pids)
        print(f"\nStopped {len(browser_pids)} leftover Playwright browser process(es).")

    still = _campaign_processes()
    print(f"\nStopped. {len(still)} campaign process(es) still running"
          f"{' -- re-run this script' if still else ''}.")
    _progress()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
