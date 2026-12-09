"""Carry on a campaign that was stopped part-way.

    python scripts/resume_campaign.py              # see what is left, write the sheet
    python scripts/resume_campaign.py --launch     # ...and start the workers on it

Resuming works because the report is the input sheet's own format: every row
that finished is already recorded in a report, under a `TestID` that means the
same thing in both files. So "what is left" is a set subtraction, and the
remainder is a valid input file.

What it does:

1. reads every `Output/UserRole_Result_w*_*.csv` (and any single-process report)
   to collect the TestIDs that have finished,
2. writes the input rows that are *not* in that set to
   `Input/UserRole_Input_remaining.csv`, preserving the original's columns and
   order exactly,
3. prints the command to run, or runs it.

A case that was mid-flight when the run stopped is simply absent from the
reports, so it comes back in the remainder. Rows are appended only once a case
completes, so there are never half-rows to reason about.

**Each resumed run gets its own run id**, and that is deliberate rather than
untidy: re-using the previous id would make the new worker 1 report overwrite
the old worker 1 report, destroying exactly the rows this script relies on.
Evidence therefore lands in one folder per leg, and `combine_reports.py` takes
several run ids at once to produce the single sheet at the end.
"""

from __future__ import annotations

import argparse
import csv
import glob
import io
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fiori.cases import read_input_text  # noqa: E402
from fiori.config import CONFIG, PROJECT_ROOT  # noqa: E402

# Every leg of a campaign runs through run_parallel, so every leg's reports are
# per-worker ones. The single-process shape is what a probe run writes, and
# those are *not* campaign work: measured here, four probe reports from earlier
# in the day claimed Test1/2/3/7/9 as finished, which would have silently
# dropped five real rows from the remainder. Opt in with --include-single if a
# single-process run really was part of the campaign.
CAMPAIGN_PATTERN = "UserRole_Result_w*_*.csv"
SINGLE_PATTERN = "UserRole_Result_2*.csv"


def _reports(output_dir: Path, include_single: bool) -> list[Path]:
    patterns = [CAMPAIGN_PATTERN] + ([SINGLE_PATTERN] if include_single else [])
    found: list[Path] = []
    for pattern in patterns:
        for path in sorted(output_dir.glob(pattern)):
            if path not in found and "sample" not in path.name:
                found.append(path)
    return found


def finished_test_ids(
    output_dir: Path, include_single: bool = False
) -> tuple[set[str], list[tuple[str, int]]]:
    """TestIDs already reported, and a per-file tally for the printout.

    Reads every *campaign* report in the folder, not just one run's: a campaign
    stopped and resumed twice has three legs, and a row finished in any of them
    must not be run again.
    """
    done: set[str] = set()
    tally: list[tuple[str, int]] = []

    for path in _reports(output_dir, include_single):
        try:
            with path.open(newline="", encoding="utf-8-sig") as handle:
                ids = [row.get("TestID", "").strip() for row in csv.DictReader(handle)]
        except OSError:
            continue
        ids = [test_id for test_id in ids if test_id]
        done.update(ids)
        tally.append((path.name, len(ids)))
    return done, tally


def write_remaining(source: Path, target: Path, done: set[str]) -> tuple[int, int]:
    """Copy the rows whose TestID is not in `done`. Returns (written, skipped)."""
    text, _encoding = read_input_text(source)
    with io.StringIO(text, newline="") as handle:
        rows = list(csv.reader(handle))

    header, data = rows[0], rows[1:]
    try:
        id_column = [name.strip().lower() for name in header].index("testid")
    except ValueError:
        raise SystemExit(f"{source} has no TestID column, so it cannot be resumed.")

    keep = [row for row in data if row and row[id_column].strip() not in done]

    # utf-8-sig: the loader reads either encoding, and Excel opens this one
    # without mangling the app names.
    with target.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(keep)
    return len(keep), len(data) - len(keep)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        default=str(CONFIG.input_file),
        help="the original sheet (default: FIORI_INPUT_FILE)",
    )
    parser.add_argument(
        "--out",
        default=str(PROJECT_ROOT / "Input" / "UserRole_Input_remaining.csv"),
        help="where to write the remaining rows",
    )
    parser.add_argument("--workers", type=int, default=8, help="workers to resume with")
    parser.add_argument(
        "--launch", action="store_true", help="start the workers on the remainder"
    )
    parser.add_argument(
        "--include-single",
        action="store_true",
        help="also count single-process reports (probe runs) as finished work",
    )
    args = parser.parse_args()

    source = Path(args.input)
    if not source.is_file():
        print(f"ERROR: {source} not found.")
        return 2

    output_dir = PROJECT_ROOT / "Output"
    done, tally = finished_test_ids(output_dir, include_single=args.include_single)

    print(f"Reports read from {output_dir}:")
    if not tally:
        print("  (none -- nothing has finished yet, so there is nothing to resume)")
    for name, count in tally:
        print(f"  {name:46} {count:>5} row(s)")
    print(f"\n{len(done)} distinct TestID(s) already finished")

    if not args.include_single:
        ignored = [
            path for path in output_dir.glob(SINGLE_PATTERN) if "sample" not in path.name
        ]
        if ignored:
            print(f"\nIgnored {len(ignored)} single-process report(s) -- those are "
                  "probe runs, not campaign legs, and their TestIDs belong to "
                  "whatever sheet they were pointed at. Their rows will be run "
                  "again. Pass --include-single to count them as done.")

    target = Path(args.out)
    written, skipped = write_remaining(source, target, done)

    print(f"Remaining sheet: {target}")
    print(f"  {written} row(s) to run, {skipped} already done")

    if not written:
        print("\nNothing left to run. Combine the reports with:")
        print("  python scripts/combine_reports.py --run-id <id> [<id> ...]")
        return 0

    command = [
        sys.executable,
        "scripts/run_parallel.py",
        "--workers",
        str(args.workers),
        "--timeout",
        "86400",
    ]
    env_line = f"FIORI_INPUT_FILE={target.relative_to(PROJECT_ROOT)}"

    if not args.launch:
        print("\nTo carry on:")
        print(f"  {env_line} python scripts/run_parallel.py --workers {args.workers} "
              f"--timeout 86400")
        print("\n(or re-run this with --launch)")
        return 0

    import os

    env = {**os.environ, "FIORI_INPUT_FILE": str(target)}
    print(f"\nLaunching {args.workers} worker(s) on the remainder...\n")
    return subprocess.call(command, cwd=PROJECT_ROOT, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
