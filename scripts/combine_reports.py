"""Merge the per-worker result sheets of a parallel run into one file.

A parallel run writes one report per worker, because four processes appending to
one CSV would interleave half-written rows. This stitches them back together in
TestID order so the campaign has a single deliverable.

Checks as it goes, because a silently short merge is the thing you would not
notice on a long run:

  * every part's header matches the expected layout, so a layout change cannot
    be merged away -- except for a part written before a column was *appended*,
    which is accepted and back-filled blank; see `_check_header`
  * duplicate TestIDs are reported -- they mean two workers ran the same row,
    which would mean the partition leaked
  * the total is compared against the input, so missing rows are named

    python scripts/combine_reports.py --run-id 20260101-090000
    python scripts/combine_reports.py --run-id 20260101-090000 --out merged.csv

A campaign that was paused and resumed has one run id per leg, so pass them all
and they merge into the one sheet:

    python scripts/combine_reports.py --run-id 20260101-090000 20260102-091500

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


def _check_header(header: list[str]) -> list[str]:
    """Columns missing from `header`, or raise if it is not a known layout.

    Exact match is the normal case. The one other header accepted is a *prefix*
    of the expected one -- a part written before a column was appended, which is
    what every existing report became the moment `Auth Error Code` was added.
    Those merge with the new columns blank.

    A prefix is safe to accept where a general subset would not be. Every column
    the part does have is in the same position with the same name, so no cell can
    land under the wrong header; the only difference is where the row stops. A
    reordered or renamed column still aborts, which is the drift this check
    exists to catch.
    """
    expected = list(RESULT_COLUMNS)
    if header == expected:
        return []
    if header == expected[: len(header)]:
        return expected[len(header) :]
    raise ValueError(
        "header does not match the expected layout and is not an earlier "
        "version of it (a column was renamed, reordered or removed)"
    )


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
    back_filled: dict[str, list[str]] = {}
    for part in parts:
        with part.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            header = reader.fieldnames or []
            try:
                missing = _check_header(header)
            except ValueError as exc:
                print(f"ERROR: {part.name} has an unexpected header -- {exc}.")
                print(f"  expected: {list(RESULT_COLUMNS)}")
                print(f"  found:    {header}")
                return 2
            part_rows = list(reader)
        if missing:
            back_filled[part.name] = missing
            # Written explicitly rather than left to DictWriter's restval, so a
            # back-filled cell is an empty string in the output exactly as a
            # freshly written one is -- not absent, and not None.
            for row in part_rows:
                for column in missing:
                    row.setdefault(column, "")
        note = f"  (back-filled {', '.join(missing)})" if missing else ""
        print(f"  {part.name}: {len(part_rows)} row(s){note}")
        rows.extend(part_rows)

    if back_filled:
        print(
            f"\nNOTE: {len(back_filled)} part(s) predate a column that has since "
            "been appended, so that column is blank on their rows. Blank there "
            "means 'this run did not record it', which is not the same as the "
            "column's own meaning for blank -- do not read those cells as a "
            "result."
        )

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
