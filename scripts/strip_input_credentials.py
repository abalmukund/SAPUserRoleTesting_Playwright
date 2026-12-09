"""Rewrite an input sheet without its credential columns.

The supplied matrix format carried `Test Password`, `SuperUserID` and
`SuperUserPassword` in plain text, which made the test matrix a password file:
gitignored, un-shareable, and impossible to publish alongside the report it
produced. None of the three is needed any more -- the run resolves them from
`.env` or an interactive prompt (see fiori/credentials.py).

This writes a credential-free copy. It never modifies the file you point it at,
because that file is the only copy of a matrix somebody has been maintaining by
hand, and because the passwords in it may be the only record of what the test
users' password actually is.

    python scripts/strip_input_credentials.py
    python scripts/strip_input_credentials.py --input Input/UserRole_Input.csv
    python scripts/strip_input_credentials.py --output Input/clean.csv

What it prints is as much the point as what it writes: the distinct passwords
and super users it found, by count, so you can confirm they really are common
across every row before putting a single value in `.env`. It prints *counts*,
never the values.

Afterwards:

1. check the new file over,
2. put the test-user password in FIORI_DEFAULT_TEST_PASSWORD, or leave it unset
   and type it once per run when prompted,
3. put the diagnostic user in FIORI_SUPER_USER / FIORI_SUPER_PASSWORD,
4. point FIORI_INPUT_FILE at the new file, or swap it into place,
5. delete the original once you are sure -- it is the only remaining copy of
   those passwords on disk.
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fiori.cases import COLUMN_ALIASES, _normalise, read_input_text  # noqa: E402
from fiori.config import PROJECT_ROOT  # noqa: E402

# The fields to drop, by canonical name. Spellings come from the loader's own
# alias table rather than a second list here, so a header this script fails to
# recognise is also one the loader would have ignored.
DROP = ("password", "super_user", "super_password")

SECRET = ("password", "super_password")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        default=str(PROJECT_ROOT / "Input" / "UserRole_Input.csv"),
        help="sheet to read (never modified)",
    )
    parser.add_argument(
        "--output",
        default="",
        help="where to write the credential-free copy "
        "(default: alongside the input, as <name>_nocreds.csv)",
    )
    parser.add_argument(
        "--keep-super-user",
        action="store_true",
        help="keep the SuperUserID column. Use when rows genuinely use "
        "different diagnostic users -- only the passwords are then removed.",
    )
    args = parser.parse_args()

    source = Path(args.input)
    if not source.is_file():
        print(f"not found: {source}")
        return 1

    drop = tuple(f for f in DROP if not (args.keep_super_user and f == "super_user"))

    target = (
        Path(args.output)
        if args.output
        else source.with_name(f"{source.stem}_nocreds{source.suffix}")
    )
    if target.resolve() == source.resolve():
        print("refusing to overwrite the input in place -- pass a different --output")
        return 1

    text, encoding = read_input_text(source)
    with io.StringIO(text, newline="") as handle:
        rows = list(csv.reader(handle))

    if not rows:
        print(f"{source} is empty")
        return 1

    header = rows[0]
    normalised = [_normalise(name) for name in header]

    # header index -> canonical name, for the columns being dropped
    dropping: dict[int, str] = {}
    for canonical in drop:
        for index, name in enumerate(normalised):
            if name in COLUMN_ALIASES[canonical] and index not in dropping:
                dropping[index] = canonical
                break

    if not dropping:
        print(f"{source.name} already has no credential columns -- nothing to do.")
        return 0

    # What is being removed, by count. Never the values: this prints to a
    # terminal, which may be logged or scrolled past somebody's shoulder.
    print(f"Read {source} as {encoding}: {len(rows) - 1} row(s)\n")
    print("Removing:")
    for index, canonical in sorted(dropping.items()):
        values = [row[index] for row in rows[1:] if index < len(row)]
        distinct = Counter(value.strip() for value in values if value.strip())
        blanks = len(values) - sum(distinct.values())
        if canonical in SECRET:
            detail = f"{len(distinct)} distinct value(s)"
            if len(distinct) == 1:
                detail += " -- common to every row, so one .env entry covers it"
            elif len(distinct) > 1:
                detail += " -- NOT common; see the note below"
        else:
            # Not a secret, so naming them is what makes the check possible.
            shown = ", ".join(name for name, _ in distinct.most_common(5))
            detail = f"{len(distinct)} distinct: {shown}"
            if len(distinct) > 5:
                detail += " ..."
        blank_note = f", {blanks} blank" if blanks else ""
        print(f"  {header[index]!r} -> {detail}{blank_note}")

    multi_secret = [
        canonical
        for index, canonical in dropping.items()
        if canonical in SECRET
        and len({row[index].strip() for row in rows[1:] if index < len(row) and row[index].strip()}) > 1
    ]
    if multi_secret:
        print(
            "\nNOTE: more than one distinct password was found, so a single "
            "\n      .env value will not cover every row. Either align them on "
            "\n      the system first, or keep that column and migrate the rest."
        )

    keep = [index for index in range(len(header)) if index not in dropping]
    with target.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        for row in rows:
            writer.writerow([row[index] if index < len(row) else "" for index in keep])

    print(f"\nWrote {target}")
    print(f"  {len(header)} columns -> {len(keep)}")
    print(f"  original left untouched: {source}")
    print(
        "\nNext: set FIORI_SUPER_USER / FIORI_SUPER_PASSWORD in .env, and either "
        "\nset FIORI_DEFAULT_TEST_PASSWORD or let the run prompt you once. Then "
        "\npoint FIORI_INPUT_FILE at the new file and delete the original -- it "
        "\nholds the only on-disk copy of those passwords."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
