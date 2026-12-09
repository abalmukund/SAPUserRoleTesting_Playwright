"""Merge the per-worker result sheets of a parallel run into one file.

A parallel run writes one report per worker, because four processes appending to
one CSV would interleave half-written rows. This stitches them back together in
TestID order so the campaign has a single deliverable.

Checks as it goes, because a silently short merge is the thing you would not
notice on an 8,419-row run:

  * every part has the exact expected header, so a layout change cannot be
    merged away
  * duplicate TestIDs are reported -- they mean two workers ran the same row,
    which would mean the partition leaked
  * the total is compared against the input, so missing rows are named

    python scripts/combine_reports.py --run-id 20261208-143154
    python scripts/combine_reports.py --run-id 20261208-143154 --out merged.csv

A campaign that was paused and resumed has one run id per leg, so pass them all
and they merge into the one sheet:

    python scripts/combine_reports.py --run-id 20261208-163324 20261209-081500

Resumed legs do not re-run finished rows, so this normally finds no duplicates;
if it does, it says which reading of them applies.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fiori.cases import load_cases  # noqa: E402
from fiori.config import CONFIG  # noqa: E402
from fiori.result_csv import RESULT_COLUMNS  # noqa: E402


def _natural(test_id: str) -> tuple:
    """Sort Test2 before Test10, which a plain string sort would not."""
    digits = "".join(ch for ch in test_id if ch.isdigit())
    return (0, int(digits)) if digits else (1, test_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    # Several ids, because a campaign that was paused and resumed has one leg
    # per run: a resumed leg must take a NEW run id (re-using the old one would
    # make the new worker 1 report overwrite the old one, losing exactly the
    # rows that said what had already finished), so the single sheet at the end
    # is assembled from all of them.
    parser.add_argument(
        "--run-id",
        required=True,
        nargs="+",
        help="the run id(s) the workers shared; pass several for a resumed campaign",
    )
    parser.add_argument("--out", default="", help="output path (default: alongside the parts)")
    args = parser.parse_args()

    out_dir = CONFIG.result_file.parent
    parts: list[Path] = []
    for run_id in args.run_id:
        found = sorted(out_dir.glob(f"UserRole_Result_w*_{run_id}.csv"))
        if not found:
            print(f"ERROR: no parts matching UserRole_Result_w*_{run_id}.csv in {out_dir}")
            return 2
        parts.extend(found)

    rows: list[dict] = []
    for part in parts:
        with part.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            header = reader.fieldnames or []
            if header != list(RESULT_COLUMNS):
                print(f"ERROR: {part.name} has an unexpected header.")
                print(f"  expected: {list(RESULT_COLUMNS)}")
                print(f"  found:    {header}")
                return 2
            part_rows = list(reader)
        print(f"  {part.name}: {len(part_rows)} row(s)")
        rows.extend(part_rows)

    seen: dict[str, int] = {}
    for row in rows:
        seen[row["TestID"]] = seen.get(row["TestID"], 0) + 1
    duplicates = sorted((t for t, n in seen.items() if n > 1), key=_natural)

    rows.sort(key=lambda r: _natural(r["TestID"]))
    stem = "_".join(args.run_id)
    target = Path(args.out) if args.out else out_dir / f"UserRole_Result_{stem}_combined.csv"
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(RESULT_COLUMNS))
        writer.writeheader()
        writer.writerows(rows)

    print(f"\nCombined {len(parts)} part(s) -> {target}  ({len(rows)} rows)")

    if duplicates:
        print(f"\nWARNING: {len(duplicates)} TestID(s) appear more than once: "
              f"{duplicates[:10]}")
        if len(args.run_id) > 1:
            print("Either two workers ran the same row (the user partition "
                  "leaked) or a row ran in two legs of a resumed campaign. The "
                  "later Execution_Time is the one to keep; the evidence for "
                  "those rows may have overlapping measured windows.")
        else:
            print("Two workers ran the same row, so the user partition leaked. "
                  "The evidence for those rows may have overlapping measured "
                  "windows.")

    # Compare against what should have run, and name what is missing.
    try:
        expected = {c.test_id for c in load_cases(CONFIG.input_file) if c.should_run}
    except Exception as exc:
        print(f"\n(could not re-read the input to check completeness: {exc})")
        return 0

    missing = sorted(expected - set(seen), key=_natural)
    if missing:
        print(f"\n{len(missing)} selected row(s) are NOT in the combined report.")
        print(f"  first few: {missing[:10]}")
        print("These are rows a worker never reached -- a killed worker, or a "
              "batch that timed out. Re-run them with FIORI_USERS set to their "
              "test users.")
    else:
        print(f"\nComplete: all {len(expected)} selected row(s) are present.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
