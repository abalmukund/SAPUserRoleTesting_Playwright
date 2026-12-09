"""Run a long campaign as a sequence of independent batches.

Why this exists. The matrix this was sized against is 8,419 rows -- roughly 152
hours end to end. Holding that in one pytest process is a bad bet: a hang, a
reboot, a dropped VPN or a single wedged dialog takes the whole run with it, and
there is no way to retry part of it.

Each batch here is its own `pytest` **process**, with its own timestamped report
and its own evidence folder. So:

  * a batch that crashes or is killed costs one batch, not the campaign
  * `--timeout` puts a hard ceiling on a batch, so a wedged browser cannot stall
    the queue indefinitely -- the batch is killed and the next one starts
  * the run can be stopped and resumed at any batch with `--from`
  * every completed row is already on disk: the report is flushed per case

What it deliberately does NOT do is run batches in parallel. Two browsers
logging into the same SAP system as different users is fine, but two *of the
same* test user is not -- SAP sessions are sticky, and the suite's whole
guarantee is that a case's evidence belongs to the user it names. Parallelism
here needs the matrix partitioned by user first.

    python scripts/run_batches.py --size 100
    python scripts/run_batches.py --size 100 --from 12 --to 20
    python scripts/run_batches.py --size 100 --timeout 9000
    python scripts/run_batches.py --size 100 --dry-run
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fiori import credentials as creds  # noqa: E402
from fiori.cases import batch_count, load_cases  # noqa: E402
from fiori.config import CONFIG, PROJECT_ROOT  # noqa: E402

# Measured on the live system: a case is about 65 seconds, dominated by the two
# shell sign-outs rather than by any of the testing.
SECONDS_PER_CASE = 65

# pytest's own exit codes, for reporting something better than a bare number.
EXIT_MEANING = {
    0: "all passed",
    1: "tests failed (findings)",
    2: "interrupted",
    3: "internal error",
    4: "usage error",
    5: "no tests collected",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=100, help="rows per batch (default 100)")
    parser.add_argument("--from", dest="start", type=int, default=1, help="first batch to run")
    parser.add_argument("--to", dest="end", type=int, default=0, help="last batch (0 = all)")
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="seconds before a batch is killed and the next one starts "
        "(0 = no limit; a sensible value is 3x the estimate)",
    )
    parser.add_argument(
        "--stop-on-error",
        action="store_true",
        help="stop the queue if a batch dies for a reason other than test failures",
    )
    parser.add_argument("--dry-run", action="store_true", help="list the batches and exit")
    args = parser.parse_args()

    if not CONFIG.has_input:
        print(f"ERROR: {CONFIG.input_file} not found.")
        return 2

    try:
        cases = load_cases(CONFIG.input_file)
    except (ValueError, FileNotFoundError) as exc:
        # Validation runs once here rather than 85 times, and before anything
        # launches: a bad row should not be discovered in batch 40.
        print(f"ERROR: {CONFIG.input_file} did not load:\n{exc}")
        return 2

    selected = [case for case in cases if case.should_run]
    if not selected:
        print("Nothing to do: the TestRun column selects no rows.")
        return 2

    total = batch_count(len(selected), args.size)
    end = args.end or total
    if not (1 <= args.start <= total):
        print(f"ERROR: --from {args.start} is outside 1..{total}.")
        return 2
    if not (args.start <= end <= total):
        print(f"ERROR: --to {end} must be between --from {args.start} and {total}.")
        return 2

    queued = end - args.start + 1
    per_batch = args.size * SECONDS_PER_CASE
    print(f"Input:    {CONFIG.input_file}")
    print(f"Selected: {len(selected)} of {len(cases)} row(s) (TestRun)")
    print(f"Batches:  {total} of {args.size}; running {args.start}..{end} ({queued})")
    print(f"Estimate: ~{_hms(per_batch)} per full batch, ~{_hms(queued * per_batch)} total")
    if args.timeout:
        print(f"Timeout:  {_hms(args.timeout)} per batch, then killed and skipped")
    print()

    if args.dry_run:
        for number in range(args.start, end + 1):
            first = (number - 1) * args.size
            rows = selected[first : first + args.size]
            print(f"  batch {number:>3}: {len(rows):>3} row(s)  "
                  f"{rows[0].test_id} .. {rows[-1].test_id}")
        return 0

    # Resolve credentials once for the whole queue, and pass them down.
    #
    # A campaign is 84 batches over several days; a prompt per batch would stop
    # the queue dead every ~108 minutes waiting for somebody to be at the
    # keyboard. Asking once, before the first batch starts, is the difference
    # between a queue you can leave running and one you cannot.
    resolved = creds.resolve(CONFIG, selected)
    gaps = resolved.describe_gaps(selected)
    if gaps:
        print("ERROR: this run has no credentials for some of its cases:")
        for problem in gaps:
            print(f"  - {problem}")
        return 2
    print(f"Creds:    {resolved.summary()}\n")

    started = time.monotonic()
    outcomes: list[tuple[int, str]] = []
    for number in range(args.start, end + 1):
        label = f"batch {number}/{total}"
        print(f"=== {label}  started {datetime.now():%H:%M:%S} ".ljust(70, "="))
        code, note = _run_batch(number, args.size, args.timeout, resolved)
        outcomes.append((number, note))
        print(f"--- {label}: {note}\n")

        # Exit 1 means test failures, which on this suite are findings and the
        # normal case -- never a reason to stop the queue.
        if args.stop_on_error and code not in (0, 1):
            print(f"Stopping: {label} ended with {note}, and --stop-on-error is set.")
            break

    print("=" * 70)
    print(f"Ran {len(outcomes)} batch(es) in {_hms(time.monotonic() - started)}")
    for number, note in outcomes:
        print(f"  batch {number:>3}: {note}")
    print("\nReports: one Output/UserRole_Result_<run-id>.csv per batch.")
    bad = [n for n, note in outcomes if "timed out" in note or "internal" in note]
    if bad:
        print(f"Re-run these: python scripts/run_batches.py --size {args.size} "
              f"--from {bad[0]} --to {bad[-1]}")
    return 0


def _run_batch(number: int, size: int, timeout: int, resolved) -> tuple[int, str]:
    """Run one batch in its own process. Never raises."""
    env = {
        **os.environ,
        # Resolved once by the parent: a batch that prompted would stall the
        # queue, and its stdout is captured anyway.
        creds.TEST_PASSWORD_ENV: resolved.test_password,
        creds.SUPER_USER_ENV: resolved.super_user,
        creds.SUPER_PASSWORD_ENV: resolved.super_password,
        "FIORI_BATCH_SIZE": str(size),
        "FIORI_BATCH": str(number),
    }
    command = [
        sys.executable, "-m", "pytest",
        "tests/test_user_role_authorization.py",
        "-q",
    ]
    try:
        completed = subprocess.run(
            command, cwd=PROJECT_ROOT, env=env, timeout=timeout or None
        )
    except subprocess.TimeoutExpired:
        # The rows that finished are already in this batch's report; the ones
        # after the wedged case are not, and are named in the re-run hint.
        return 124, f"TIMED OUT after {_hms(timeout)} -- killed, moving on"
    except KeyboardInterrupt:
        raise
    except Exception as exc:  # pragma: no cover -- spawn failure
        return 3, f"could not start pytest: {exc}"

    code = completed.returncode
    return code, f"exit {code} ({EXIT_MEANING.get(code, 'unknown')})"


def _hms(seconds: float) -> str:
    return str(timedelta(seconds=int(seconds)))


if __name__ == "__main__":
    raise SystemExit(main())
