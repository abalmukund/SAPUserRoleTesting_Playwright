"""One entry point for every way of running the suite.

    python run.py sequential                     every selected row, one browser
    python run.py sequential -k F2680            just the rows matching a filter
    python run.py parallel --workers 8           partitioned by test user
    python run.py batches --size 100             sequential, in resumable chunks
    python run.py check                          verify the setup and exit
    python run.py list                           show what would run, run nothing

Add `--dry-run` to `parallel` or `batches` to see the plan without opening a
browser.

## Which mode to use

**sequential** is the default and the one to start with. One browser, one row at
a time, output in order, and a `KeyboardInterrupt` stops it immediately. Use it
while you are shaking out selectors for a new system, and for any run small
enough that wall-clock does not matter.

**parallel** partitions the rows **by test user** and gives each worker its own
process, browser and report. The partitioning is not an implementation detail
you can ignore: the diagnostics (SU53, the Gateway error log) are read per user
over a time window, so two workers sharing a user would read each other's
authorization failures and attribute them to the wrong row. Workers therefore
get whole users, which also means the partitions are only as even as your
users' row counts.

**batches** runs sequentially but in fixed-size chunks, each its own pytest
process. Slower than parallel and that is the point: a crash costs one batch,
memory is reclaimed between chunks, and you can stop after any batch and resume
at the next one. Use it on a system that gets flaky over long sessions.

All three write the same report format, so a run can change mode between legs
and still combine into one sheet at the end.

This file only dispatches -- the modes live in `scripts/`, and anything you can
do here you can also do by calling those directly or by running pytest yourself.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

TEST_FILE = "tests/test_user_role_authorization.py"


def _run(command: list[str]) -> int:
    print("+ " + " ".join(command))
    return subprocess.call(command, cwd=PROJECT_ROOT)


def sequential(extra: list[str]) -> int:
    """Plain pytest. Everything after the mode is passed straight through."""
    return _run([sys.executable, "-m", "pytest", TEST_FILE, *extra])


def parallel(extra: list[str]) -> int:
    return _run([sys.executable, "scripts/run_parallel.py", *extra])


def batches(extra: list[str]) -> int:
    return _run([sys.executable, "scripts/run_batches.py", *extra])


def check(extra: list[str]) -> int:
    return _run([sys.executable, "scripts/check_setup.py", *extra])


def show(_extra: list[str]) -> int:
    """What would run, without running it.

    Worth its own mode: the commonest surprise on a first run is a sheet that
    selects far more or far fewer rows than expected, because `TestRun` is
    blank somewhere or the file still has a stale filter in it.
    """
    from fiori.cases import load_cases
    from fiori.config import CONFIG

    if not CONFIG.has_input:
        print(f"ERROR: {CONFIG.input_file} not found.")
        print("Copy Input/UserRole_Input.example.csv and fill it in.")
        return 2

    cases = load_cases(CONFIG.input_file)
    selected = [case for case in cases if case.should_run]
    by_user: dict[str, int] = {}
    for case in selected:
        by_user[case.user] = by_user.get(case.user, 0) + 1

    print(f"{CONFIG.input_file}")
    print(f"  {len(cases)} row(s), {len(selected)} selected by TestRun, "
          f"{len(by_user)} test user(s)")
    if not selected:
        print("\nNothing selected. Rows run when TestRun is Y; blank and N hold "
              "a row back.")
        return 0

    print("\nRows per user (the unit of parallel partitioning):")
    for user, count in sorted(by_user.items(), key=lambda item: -item[1])[:15]:
        print(f"  {user:24} {count:>6}")
    if len(by_user) > 15:
        print(f"  ... and {len(by_user) - 15} more user(s)")

    busiest = max(by_user.values())
    print(f"\nWith one worker per user, the longest worker has {busiest} row(s): "
          "no number of workers finishes sooner than that.")
    return 0


MODES = {
    "sequential": sequential,
    "parallel": parallel,
    "batches": batches,
    "check": check,
    "list": show,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="run.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("mode", choices=sorted(MODES), help="how to run")
    parser.add_argument(
        "extra",
        nargs=argparse.REMAINDER,
        help="arguments passed through to the mode (e.g. --workers 8, -k F2680)",
    )
    args = parser.parse_args(argv)
    return MODES[args.mode](args.extra)


if __name__ == "__main__":
    raise SystemExit(main())
