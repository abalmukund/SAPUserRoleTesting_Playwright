"""Run the campaign as several worker processes, partitioned by test user.

Why partition by **user** and not by row count. A test user's SU53 data is
their own, so two workers holding different users cannot read each other's
evidence. Two workers holding the *same* user would overlap each other's
measured windows and attribute one row's denials to another -- which is the one
way this suite can produce confident, wrong findings. So every row for a user
stays in one process, and the process order within a user is the file order.

Measured on this system before building this (scripts/probe_parallel.py):

  * two concurrent Web GUI sessions as the SAME super user coexisted -- no
    multiple-logon dialog, and neither killed the other
  * each session's SU53 kept its own target user after both had been filtered

That is what makes this safe, and it is worth re-running that probe on any new
system before trusting this script there.

What it does NOT fix: the Gateway error log is system-wide and read without
scrolling. Running several users at once multiplies the arrival rate, so an
entry can scroll off the visible page. The suite now detects that and reports
`Fiori_gateway_errorlog` as `Not Executed` rather than a `Passed` it has not
earned -- see sap_parse.gateway_page_covers_window. Expect more of those as the
worker count rises; that is the guard working, not a regression.

    python scripts/run_parallel.py --workers 4 --dry-run
    python scripts/run_parallel.py --workers 4
    python scripts/run_parallel.py --workers 4 --timeout 86400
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
from fiori.cases import load_cases, partition_by_user  # noqa: E402
from fiori.config import CONFIG, PROJECT_ROOT  # noqa: E402

SECONDS_PER_CASE = 65


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=4, help="parallel processes (default 4)")
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="seconds before a worker is killed (0 = no limit)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=0,
        help="run only the FIRST this-many rows of each worker's partition. For "
        "smoke-testing concurrency, not for a real campaign -- it does not run "
        "the partition in successive batches",
    )
    parser.add_argument("--dry-run", action="store_true", help="show the partition and exit")
    args = parser.parse_args()

    if args.workers < 1:
        print("ERROR: --workers must be at least 1.")
        return 2
    if not CONFIG.has_input:
        print(f"ERROR: {CONFIG.input_file} not found.")
        return 2

    try:
        cases = load_cases(CONFIG.input_file)
    except (ValueError, FileNotFoundError) as exc:
        # Validate once, here, rather than four times in parallel.
        print(f"ERROR: {CONFIG.input_file} did not load:\n{exc}")
        return 2

    selected = [case for case in cases if case.should_run]
    if not selected:
        print("Nothing to do: the TestRun column selects no rows.")
        return 2

    buckets = partition_by_user(selected, args.workers)
    counts = {user: sum(1 for c in selected if c.user == user) for user in
              {c.user for c in selected}}
    loads = [sum(counts[u] for u in bucket) for bucket in buckets]

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    total = len(selected)
    slowest = max(loads)
    print(f"Input:    {CONFIG.input_file}")
    print(f"Selected: {total} row(s) across {len(counts)} test user(s)")
    print(f"Workers:  {len(buckets)} (asked for {args.workers})")
    print(f"Run id:   {run_id}  -> evidence/{run_id}/, one report per worker")
    print(f"Serial:   ~{_hms(total * SECONDS_PER_CASE)}")
    print(f"Parallel: ~{_hms(slowest * SECONDS_PER_CASE)} "
          f"(set by the busiest worker, {slowest} rows)")
    heaviest = max(counts.values())
    if heaviest == slowest:
        print(f"          that worker is one user ({heaviest} rows) -- "
              "more workers cannot beat this")
    print()
    for index, (bucket, load) in enumerate(zip(buckets, loads), start=1):
        print(f"  worker {index}: {load:>5} row(s), {len(bucket):>2} user(s)  "
              f"~{_hms(load * SECONDS_PER_CASE)}")
        print(f"            {', '.join(bucket)}")
    print()

    if args.dry_run:
        return 0

    # Resolve credentials ONCE, here, and hand them to the workers.
    #
    # Two reasons it cannot be left to the workers. A prompt in a child whose
    # stdout is redirected to a log file is a prompt nobody sees -- the run
    # would look wedged at zero progress. And eight children each asking for
    # the same password is eight chances to mistype it, hours apart.
    #
    # The values travel in the child's environment block. That is readable by
    # this same user and nobody else, which is the same trust boundary as the
    # .env file these normally come from -- and unlike a command-line argument
    # it does not show up in a process listing.
    resolved = creds.resolve(CONFIG, selected)
    gaps = resolved.describe_gaps(selected)
    if gaps:
        print("ERROR: this run has no credentials for some of its cases:")
        for problem in gaps:
            print(f"  - {problem}")
        return 2
    print(f"Creds:    {resolved.summary()}\n")

    log_dir = PROJECT_ROOT / "Output" / f"logs-{run_id}"
    log_dir.mkdir(parents=True, exist_ok=True)
    print(f"Worker output -> {log_dir}\\worker<N>.log\n")

    started = time.monotonic()
    running = []
    for index, bucket in enumerate(buckets, start=1):
        running.append(
            _start_worker(index, bucket, run_id, log_dir, args.batch_size, resolved)
        )
        print(f"  started worker {index} (pid {running[-1][1].pid})")
    print()

    outcomes = _wait(running, args.timeout, loads)

    print("=" * 72)
    print(f"Finished in {_hms(time.monotonic() - started)}")
    for index, note in outcomes:
        print(f"  worker {index}: {note}")
    print(f"\nReports:  Output/UserRole_Result_w*_{run_id}.csv")
    print(f"Evidence: evidence/{run_id}/")
    print(f"Combine:  python scripts/combine_reports.py --run-id {run_id}")
    return 0


def _start_worker(
    index: int,
    users: list[str],
    run_id: str,
    log_dir: Path,
    batch_size: int,
    resolved,
):
    """Launch one worker. Its whole partition, its own report, its own log."""
    env = {
        **os.environ,
        # Already resolved by the parent, so no worker ever prompts. A worker
        # that found these unset would try to, into a redirected stdout.
        creds.TEST_PASSWORD_ENV: resolved.test_password,
        creds.SUPER_USER_ENV: resolved.super_user,
        creds.SUPER_PASSWORD_ENV: resolved.super_password,
        "FIORI_USERS": ",".join(users),
        # One shared run id, so four workers write into one evidence folder
        # instead of four named seconds apart.
        "FIORI_RUN_ID": run_id,
        # Distinct report per worker. The run id is appended by the suite, so
        # these come out as UserRole_Result_w1_<run_id>.csv.
        "FIORI_RESULT_FILE": f"Output/UserRole_Result_w{index}.csv",
    }
    if batch_size > 0:
        # Batch 1 only, deliberately: this is the smoke-test switch. A worker
        # runs its partition in ONE process, so there is nothing here that
        # walks it through successive batches -- and a campaign launched with
        # --batch-size would quietly test only the first few rows per worker.
        #
        # Per-worker resilience comes from somewhere else: the report is
        # appended per case, so a worker that is killed or wedged still leaves
        # every completed row on disk, and the rest can be re-run by filtering
        # the report. See scripts/run_batches.py for real batching.
        env["FIORI_BATCH_SIZE"] = str(batch_size)
        env["FIORI_BATCH"] = "1"

    handle = (log_dir / f"worker{index}.log").open("w", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "pytest", "tests/test_user_role_authorization.py", "-q"],
        cwd=PROJECT_ROOT,
        env=env,
        stdout=handle,
        stderr=subprocess.STDOUT,
    )
    return index, process, handle


def _wait(running: list, timeout: int, loads: list[int]) -> list[tuple[int, str]]:
    """Wait for every worker, reporting as each finishes."""
    deadline = time.monotonic() + timeout if timeout else None
    outcomes: list[tuple[int, str]] = []
    pending = list(running)

    while pending:
        time.sleep(5)
        still: list = []
        for index, process, handle in pending:
            code = process.poll()
            if code is None:
                if deadline and time.monotonic() > deadline:
                    process.kill()
                    handle.close()
                    outcomes.append((index, f"KILLED after {_hms(timeout)}"))
                    print(f"  worker {index}: KILLED (timeout)")
                    continue
                still.append((index, process, handle))
                continue
            handle.close()
            note = {0: "all passed", 1: "finished with findings"}.get(
                code, f"exit {code}"
            )
            outcomes.append((index, note))
            print(f"  worker {index}: {note}  "
                  f"({len(outcomes)}/{len(running)} done)")
        pending = still

    return sorted(outcomes)


def _hms(seconds: float) -> str:
    return str(timedelta(seconds=int(seconds)))


if __name__ == "__main__":
    raise SystemExit(main())
