"""Loads the test matrix from Input/UserRole_Input.csv.

The input file says *what* to test: the TestID, the test user, the launchpad URL,
and which app to open. Credentials are no longer part of that -- they come from
the environment or a prompt (fiori/credentials.py), so the sheet holds no
secrets.

Column names are matched through an alias table rather than exactly, so minor
header edits (spacing, capitalisation, `Test User ID` vs `user`) do not break
the loader.

**There is no `expected` column in the supplied format**, so every row defaults
to `allowed`: the user is expected to reach the app. Add an `expected` column
with `denied` on a row to assert the opposite -- see README.

**The `TestRun` column selects which rows execute** -- `Y` runs a row, anything
else holds it back. Every row is still *returned* from `load_cases`, with
`should_run` set, so a run can report what it skipped rather than have those
rows vanish silently. Filtering is the caller's job.

Content validation is applied only to selected rows, so a half-finished row can
be parked with `TestRun=N` instead of blocking the whole file. TestID uniqueness
is checked across every row regardless: a duplicate would make two rows
indistinguishable in the report whichever of them ran.

**This file no longer has to carry credentials.** The supplied format held
`Test Password`, `SuperUserID` and `SuperUserPassword` in plain text, which made
the test matrix a password file. They are now resolved once per run from the
environment or an interactive prompt -- see fiori/credentials.py -- so a sheet
with none of those columns loads fine.

The columns are still *read* when present, and a value in the sheet still wins,
so a large matrix can be emptied of credentials gradually rather than in one
commit. Where they do appear they are handled as before: `Input/` is gitignored,
they are excluded from the dataclass repr so they cannot leak into a traceback,
and nothing writes them to the evidence manifest or the result sheet.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ALLOWED = "allowed"
DENIED = "denied"
EXPECTED_VALUES = (ALLOWED, DENIED)

# Canonical field -> accepted header spellings (normalised).
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "test_id": ("testid", "test_id"),
    "user": ("test_user_id", "user", "userid", "user_id"),
    "password": ("test_password", "password", "user_password"),
    "super_user": ("superuserid", "super_user_id", "super_user", "superuser"),
    "super_password": (
        "superuserpassword",
        "super_user_password",
        "super_password",
        "superpassword",
    ),
    "connection_name": ("sapconnectionname", "sap_connection_name", "connection_name"),
    "language": ("language", "lang", "sap_language"),
    "business_role": ("business_role", "businessrole", "role"),
    "system": ("system", "system_label"),
    "client": ("client", "sap_client"),
    "url": ("url", "launchpad_url", "fiori_url"),
    "app_id": ("fiori_app_id", "app_id", "appid"),
    "app_name": ("fiori_app_name", "app_name", "appname"),
    "search_name": ("searchappname", "search_app_name", "search_name", "search"),
    "tile": ("tile", "tile_title"),
    "app_hash": ("app_hash", "intent", "hash"),
    "expected": ("expected", "expected_result", "expectation"),
    "test_run": ("testrun", "test_run", "run", "execute", "active", "enabled"),
    "notes": ("notes", "note", "comment", "comments"),
}

# Values of the TestRun column that mean "run this row". Everything else means
# do not -- including a blank, which is the safer default for a column whose
# whole purpose is to hold rows back.
#
# The one exception is an input file with no TestRun column at all: that is the
# older format, and every row in it runs. Absent is not the same as blank.
TEST_RUN_YES = ("y", "yes", "true", "1", "x", "run")

# Columns the sheet must have. Credentials are deliberately NOT among them.
#
# They used to be: `Test Password`, `SuperUserID` and `SuperUserPassword` were
# required, which forced every matrix to be a password file. They are now
# resolved per run from the environment or a prompt -- see fiori/credentials.py
# -- and the columns are read when present purely so a sheet that still has
# them keeps working during the migration.
#
# `url` stays required. It is not a secret, it varies per row, and a run that
# guessed it would test a different system than the sheet claims.
REQUIRED_FIELDS = ("test_id", "user", "url")


def _normalise(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (header or "").strip().lower()).strip("_")


# The separator between a Fiori app's TITLE and its SUBTITLE, as opposed to a
# hyphen that is part of a word.
#
# Spaces on BOTH sides, deliberately. "Manage Purchase Orders - Advanced" is a
# title plus a subtitle; "Pre-Delivery Inspection" and "Multi-Level BOM" are
# single words that happen to contain a hyphen, and splitting those at the
# hyphen would search for "Pre" and "Multi".
NAME_QUALIFIER_SEPARATOR = " - "

# Every dash character that can stand where the sheet means " - ".
#
# The ASCII hyphen is what somebody types; the rest are what Excel SUBSTITUTES.
# Autocorrect turns "A - B" into "A – B" as you type it, and the maintainer never
# sees the difference. Measured on the 3,923-row matrix: 3 app names carried an
# en dash, and all 9 rows using them reported Failed -- the apps were never found
# because the rule was looking for a character the sheet no longer contained.
#
#     Log Archival – Delete/Export to ZIP
#     Customer 360° View – Version 2
#     Material Inventory Values – Balance summary
#
# U+00AD SOFT HYPHEN is deliberately absent. It renders as nothing, so it is not
# a separator anybody can see, and it appears INSIDE words as a line-break hint.
_DASH = r"[-‐‑‒–—―−]"

# One title/subtitle boundary, however many dashes the sheet put in it.
#
# Whitespace is required on BOTH sides, for the reason above -- `\s+-` will not
# match the hyphen in "Receivable-overdue" and the trailing `\s+` will not match
# "Receivable -overdue". The middle group absorbs a repeated separator, so the
# supplied sheet's "Calculate Work in Process  - - Collective" is ONE boundary
# rather than a boundary followed by a segment that still begins with a dash.
_SEPARATOR = re.compile(rf"\s+{_DASH}(?:\s*{_DASH})*\s+")


def title_and_subtitle(app_name: str) -> tuple[str, str]:
    """An app name split into the tile's title and its subtitle.

    Confirmed against the live App Finder: where an input row names an app
    "Where-Used List - Profit Centers", the tile renders as

        Where-Used List          <- title
        Profit Centers           <- subtitle

    on two lines, in two separate DOM elements. The " - " in the sheet is how
    the two were flattened into one cell; it is not part of either.

    Split on the FIRST separator only. "Run Settlement - Projects - Actual
    (Collective)" could be titled "Run Settlement" or "Run Settlement -
    Projects" depending on the app, and only the first boundary is certain --
    everything after it is treated as subtitle, and `search_candidates` tries
    the intermediate splits as well.
    """
    name = " ".join((app_name or "").split())
    parts = _SEPARATOR.split(name, maxsplit=1)
    if len(parts) == 1:
        return name, ""
    return parts[0].strip(), normalised_search_name(parts[1])


def normalised_search_name(app_name: str) -> str:
    """An app name with every " - " turned into a plain space.

    The rule that replaced `search_stem`. Where that one TRUNCATED at the first
    separator and searched for the part before it, this keeps the whole string
    and only removes the dashes:

        "Manage Prices - Sales"        -> "Manage Prices Sales"
        "A - B - C"                    -> "A B C"
        "Pre-Delivery Inspection"      -> unchanged (no spaces around the hyphen)

    Why the change: truncating threw away words that identify WHICH app is
    meant. 12 collision groups covering 520 rows shared a stem with a sibling
    app, so the shortened term could match either and the suite had no way to
    prefer the right one -- measured as a 12.6% wrong-app rate on rows whose
    identity could be verified. Keeping every word lets the search engine rank
    on all of them.

    This is no longer what gets TYPED -- see `RoleCase.search_term`, which types
    the title alone because the search box matched the joined phrase poorly. It
    is now the longest entry in `search_candidates`: the form a result's own
    text is compared against, where title and subtitle are both present.

    Any dash variant counts, not just the ASCII hyphen -- see `_DASH`. Excel
    substitutes an en dash as you type, and three app names in the supplied
    matrix carry one.

    Spaces on BOTH sides still, for the reason in NAME_QUALIFIER_SEPARATOR: a
    hyphen inside a word is part of the word.

    Runs of whitespace are collapsed, so "A -  - B" yields "A B" rather than a
    term with a double space in it that no tile title contains.

    A repeated separator is ONE boundary. Matching a single dash at a time and
    replacing left to right would leave the supplied sheet's doubled form
    "Calculate Work in Process  - - Collective" as
    "Calculate Work in Process - Collective" -- still carrying the separator the
    whole rule exists to remove.
    """
    name = (app_name or "").strip()
    return " ".join(_SEPARATOR.sub(" ", name).split())


def search_candidates(app_name: str) -> tuple[str, ...]:
    """Names to match a search result against, most specific first.

    Built by dropping trailing subtitle segments one at a time:

        "Where-Used List - Profit Centers"
            -> ("Where-Used List Profit Centers", "Where-Used List")

        "Run Settlement - Projects - Actual (Collective)"
            -> ("Run Settlement Projects Actual (Collective)",
                "Run Settlement Projects",
                "Run Settlement")

    Most specific first so a tile carrying the subtitle always beats a
    same-titled sibling that does not. The last entry is the bare title, which
    every candidate tile shares -- reaching it means the subtitle could not be
    confirmed, and the `Fiori App ID` check is then what decides whether the
    right app opened.

    A name with no separator yields a single candidate, so a caller needs no
    special case for the common row.
    """
    name = " ".join((app_name or "").split())
    if not name:
        return ()

    segments = [
        segment.strip() for segment in _SEPARATOR.split(name) if segment.strip()
    ]
    return tuple(
        " ".join(" ".join(segments[: count]).split())
        for count in range(len(segments), 0, -1)
    )


@dataclass(frozen=True)
class RoleCase:
    """One row of the input file."""

    test_id: str
    user: str
    url: str

    # Credential fields, all optional: the sheet does not have to carry them,
    # and on a migrated sheet they are simply absent. They exist so a sheet that
    # still has the columns keeps working -- fiori/credentials.py supplies them
    # per run otherwise, and is what the test reads.
    #
    # `super_user` moved below `url` when it stopped being required. Both
    # constructors use keywords, so no caller depends on the old position.
    #
    # repr=False keeps the passwords out of tracebacks and pytest's own output.
    super_user: str = ""
    password: str = field(default="", repr=False)
    super_password: str = field(default="", repr=False)

    app_id: str = ""
    app_name: str = ""
    search_name: str = ""
    tile: str = ""
    app_hash: str = ""

    business_role: str = ""
    system: str = ""
    client: str = ""
    language: str = ""
    connection_name: str = ""

    expected: str = ALLOWED
    # Raw TestRun cell. Kept as written so the run log can quote it back.
    test_run: str = ""
    notes: str = ""
    row_number: int = 0

    # ------------------------------------------------------------- navigation

    @property
    def should_run(self) -> bool:
        """Whether the TestRun column selects this row for execution."""
        return self.test_run.strip().lower() in TEST_RUN_YES

    @property
    def expects_access(self) -> bool:
        return self.expected == ALLOWED

    @property
    def subtitle(self) -> str:
        """The tile subtitle this row's app name carries, if any."""
        return title_and_subtitle(self.app_name)[1]

    @property
    def search_term(self) -> str:
        """What to type into the launchpad search box.

        Prefers SearchAppName: the supplied input uses it as a deliberately
        shorter, cleaner form of the app name. Row 9 of the sample, for example,
        is named "Calculate Work in Process  - - Collective" but searched for as
        "Calculate Work in Process - Collective". SearchAppName is used verbatim:
        somebody who filled that column has already said what to search for, and
        second-guessing it would make the column less useful the more carefully
        it was filled in.

        With no SearchAppName, the app name's TITLE is typed -- the part before
        the first " - " -- because the part after it is the tile's subtitle (see
        `title_and_subtitle`) and the search box ranks poorly on the two joined.
        Measured on the live App Finder: typing the joined phrase "Run Settlement
        Projects Actual (Collective)" returned no apps at all, while the three
        rows whose joined phrase did return their app matched on title alone too.
        Typing less and matching more is the safer division of labour, because
        a result that never appears cannot be matched at any precision.

        Precision does not suffer, which is what distinguishes this from the old
        `search_stem` truncation: the typed term got shorter, but the matcher now
        compares against `search_candidates`, subtitle included, so a sibling app
        sharing the title can no longer win. The stem's 12.6% wrong-app rate came
        from having nothing but the stem to match on.

        This is the value the report writes back into its own SearchAppName
        column, so that cell always answers "what was actually typed" -- whether
        it came from the input or was derived here.
        """
        if self.search_name:
            return self.search_name
        return title_and_subtitle(self.app_name)[0]

    @property
    def match_names(self) -> tuple[str, ...]:
        """Names a search result may match, most specific first.

        The app name's full candidate ladder, then SearchAppName if the sheet
        supplied one. Deduplicated, order preserved, blanks dropped -- a row
        whose two columns agree should not make the matcher do the same work
        twice over a page of tiles.
        """
        ordered = [*search_candidates(self.app_name), self.search_name.strip()]
        seen: dict[str, None] = {}
        for name in ordered:
            if name:
                seen.setdefault(name, None)
        return tuple(seen)

    @property
    def target(self) -> str:
        """Human-readable description of what this case opens."""
        return self.app_name or self.search_name or self.app_id or self.tile

    @property
    def case_id(self) -> str:
        """Filesystem- and pytest-safe identifier, used for evidence folders."""
        raw = "-".join(part for part in (self.test_id, self.user, self.app_id) if part)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_")
        return slug or f"row{self.row_number}"

    # -------------------------------------------------------------------- URLs

    @property
    def launchpad_url(self) -> str:
        """The row's URL, with sap-client and sap-language filled in.

        Rows in the supplied file are inconsistent: the first carries
        `?sap-client=200&sap-language=EN`, the rest carry none but populate the
        Client and Language columns. Both are normalised to the same request so
        a run does not silently land in a different client or language.
        """
        return _with_params(self.url, self.client, self.language)

    @property
    def base_url(self) -> str:
        """Scheme and host of the row's URL, for building Web GUI URLs."""
        parsed = urlsplit(self.url)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError(f"{self.url!r} is not an absolute URL")
        return f"{parsed.scheme}://{parsed.netloc}"

    def __str__(self) -> str:
        return f"{self.test_id} {self.user} -> {self.target} ({self.expected})"


def _with_params(url: str, client: str, language: str) -> str:
    """Add sap-client / sap-language to `url` without overwriting existing ones."""
    parsed = urlsplit(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if client and "sap-client" not in query:
        query["sap-client"] = client
    if language and "sap-language" not in query:
        query["sap-language"] = language
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment)
    )


# Encodings tried, in order, when reading the input file.
#
# `utf-8-sig` first because that is what this project writes. `cp1252` second
# because that is what Excel writes on a Windows machine, and the input file is
# maintained in Excel: a real input file failed to load at all on byte 0x96
# -- the en-dash in "Customer 360 - View", along with non-breaking spaces and
# degree signs elsewhere. A UnicodeDecodeError on row 150 of several thousand is an
# unhelpful way to find that out, and "save as UTF-8" is not a reasonable thing
# to demand of whoever maintains the sheet.
INPUT_ENCODINGS = ("utf-8-sig", "cp1252")


def select_users(cases: list["RoleCase"], users: tuple[str, ...]) -> list["RoleCase"]:
    """The rows belonging to `users`, in file order. All of them if `users` is empty.

    This is the axis the parallel runner partitions on, and *why* it partitions
    on this axis rather than on row count: a test user's SU53 data is their own,
    so two workers holding different users cannot read each other's evidence --
    while two workers holding the same user would overlap each other's
    measured windows and attribute one row's denials to another.

    Raises on a user that is not in the file. A worker handed a typo would
    otherwise test nothing and report success, and on a campaign split across
    several processes that is the failure nobody notices.
    """
    if not users:
        return list(cases)

    wanted = {user.strip().upper() for user in users if user.strip()}
    present = {case.user.strip().upper() for case in cases}
    missing = sorted(wanted - present)
    if missing:
        raise ValueError(
            f"FIORI_USERS names {len(missing)} user(s) that are not in the input "
            f"file: {missing}. Users present: {sorted(present)[:10]}"
            f"{' ...' if len(present) > 10 else ''}"
        )
    return [case for case in cases if case.user.strip().upper() in wanted]


def partition_by_user(
    cases: list["RoleCase"], workers: int
) -> list[list[str]]:
    """Split the file's test users across `workers`, balancing row counts.

    Longest-processing-time-first: the heaviest user goes to the emptiest
    worker. That matters here because the distribution is very uneven -- on the
    supplied matrix the busiest user has 737 rows and the lightest 74, so naive
    round-robin would leave one worker running hours after the rest had
    finished.

    A user is never split, so the slowest worker can never be faster than the
    heaviest single user. On the supplied matrix that is a floor of 737 rows --
    about 13 hours -- no matter how many workers are added.
    """
    counts: dict[str, int] = {}
    for case in cases:
        counts[case.user] = counts.get(case.user, 0) + 1

    buckets: list[list[str]] = [[] for _ in range(max(workers, 1))]
    load = [0] * max(workers, 1)
    for user, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        lightest = load.index(min(load))
        buckets[lightest].append(user)
        load[lightest] += count

    # Drop empties so the caller never starts a worker with nothing to do.
    return [sorted(b) for b in buckets if b]


def batch_count(total: int, batch_size: int) -> int:
    """How many batches `total` rows divide into. 0 means "no batching"."""
    if batch_size <= 0 or total <= 0:
        return 1
    return -(-total // batch_size)  # ceiling division


def select_batch(
    cases: list["RoleCase"], batch_size: int, batch_number: int
) -> list["RoleCase"]:
    """The `batch_number`-th slice of `cases`, 1-based. All of them if unbatched.

    Applied to the rows TestRun already selected, in file order, so the two
    controls compose rather than fight: TestRun says which rows are in the
    campaign at all, and the batch says how much of it this process runs.

    An out-of-range batch raises instead of returning nothing. On a large
    file that is the difference between "batch 90 does not exist, there are 85"
    and a run that reports success having tested nothing -- and when you are
    driving 85 sequential batches from a script, a silently empty one is exactly
    the failure you would not notice.
    """
    if batch_size <= 0:
        return list(cases)

    total = batch_count(len(cases), batch_size)
    if batch_number < 1 or batch_number > total:
        raise ValueError(
            f"FIORI_BATCH={batch_number} is out of range: {len(cases)} selected "
            f"row(s) at FIORI_BATCH_SIZE={batch_size} make {total} batch(es), "
            f"so valid values are 1..{total}."
        )

    start = (batch_number - 1) * batch_size
    return list(cases[start : start + batch_size])


def read_input_text(path: Path) -> tuple[str, str]:
    """The input file's text, and the encoding it was read with.

    Falls back rather than failing, and reports which encoding won so a run can
    say so out loud -- a silent fallback that quietly mangles an app name would
    be worse than the crash it replaces.
    """
    raw = path.read_bytes()
    for encoding in INPUT_ENCODINGS:
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    # Last resort. Losing a whole multi-thousand-row run over one unknown byte is the
    # worse outcome; the replacement character is visible in the report.
    return raw.decode("cp1252", errors="replace"), "cp1252 (with replacements)"


def load_cases(path: Path) -> list[RoleCase]:
    """Read and validate the input file.

    Validation is strict and happens before a browser is ever launched: a typo
    in row 40 should fail in under a second, not twenty minutes into a run --
    and on a file this size, not six days into one.
    """
    if not path.is_file():
        raise FileNotFoundError(
            f"Input file not found: {path}. "
            "Copy Input/UserRole_Input.example.csv to it, or set FIORI_INPUT_FILE."
        )

    text, _encoding = read_input_text(path)
    # newline="" is what csv needs to handle newlines inside quoted fields.
    with io.StringIO(text, newline="") as handle:
        reader = csv.reader(handle)
        try:
            raw_header = next(reader)
        except StopIteration:
            raise ValueError(f"{path} is empty -- it needs at least a header row.") from None

        # header position -> canonical field name
        mapping: dict[int, str] = {}
        normalised = [_normalise(name) for name in raw_header]
        for canonical, aliases in COLUMN_ALIASES.items():
            for index, name in enumerate(normalised):
                if name in aliases and index not in mapping:
                    mapping[index] = canonical
                    break

        found = set(mapping.values())
        missing = [name for name in REQUIRED_FIELDS if name not in found]
        if missing:
            raise ValueError(
                f"{path} is missing required column(s): {missing}.\n"
                f"Found headers: {raw_header}\n"
                f"Accepted spellings: "
                + ", ".join(f"{name}={COLUMN_ALIASES[name]}" for name in missing)
            )

        cases: list[RoleCase] = []
        problems: list[str] = []
        seen_test_ids: dict[str, int] = {}

        for offset, raw_row in enumerate(reader):
            row_number = offset + 2  # +1 header, +1 for 1-based lines

            values = {
                canonical: (raw_row[index].strip() if index < len(raw_row) else "")
                for index, canonical in mapping.items()
            }

            # Skip blank lines and # comment rows.
            if not any(values.values()):
                continue
            if values.get("test_id", "").startswith("#") or values.get("user", "").startswith("#"):
                continue

            label = values.get("test_id") or f"row {row_number}"

            # An input file with no TestRun column is the older format: every
            # row in it runs. A file that *has* the column but leaves a cell
            # blank is holding that row back deliberately.
            if "test_run" in found:
                test_run = values.get("test_run", "")
            else:
                test_run = "Y"
            selected = test_run.strip().lower() in TEST_RUN_YES

            # Content is only validated for rows that will actually run, so an
            # incomplete row can be parked with TestRun=N instead of blocking
            # the whole file. TestID uniqueness is still checked for every row,
            # below: a duplicate would make two rows indistinguishable in the
            # report whichever of them ran.
            if selected:
                for name in REQUIRED_FIELDS:
                    if not values.get(name):
                        problems.append(f"row {row_number} ({label}): {name!r} is empty")

                if not (
                    values.get("search_name")
                    or values.get("app_name")
                    or values.get("tile")
                    or values.get("app_hash")
                ):
                    problems.append(
                        f"row {row_number} ({label}): needs 'SearchAppName', 'Fiori App Name', "
                        "'tile', or 'app_hash' to know what to open"
                    )

            expected = (values.get("expected") or ALLOWED).lower()
            if expected not in EXPECTED_VALUES:
                problems.append(
                    f"row {row_number} ({label}): 'expected' is {values.get('expected')!r}, "
                    f"must be one of {EXPECTED_VALUES} (or left blank for {ALLOWED!r})"
                )
                expected = ALLOWED

            url = values.get("url", "")
            if url and not urlsplit(url).scheme:
                problems.append(
                    f"row {row_number} ({label}): URL {url!r} is not absolute "
                    "(it needs https://...)"
                )

            test_id = values.get("test_id", "")
            if test_id in seen_test_ids:
                problems.append(
                    f"row {row_number} ({label}): TestID {test_id!r} already used on row "
                    f"{seen_test_ids[test_id]}. TestIDs must be unique -- they key the "
                    "result sheet."
                )
            elif test_id:
                seen_test_ids[test_id] = row_number

            cases.append(
                RoleCase(
                    test_id=test_id,
                    user=values.get("user", ""),
                    password=values.get("password", ""),
                    super_user=values.get("super_user", ""),
                    super_password=values.get("super_password", ""),
                    url=url,
                    app_id=values.get("app_id", ""),
                    app_name=values.get("app_name", ""),
                    search_name=values.get("search_name", ""),
                    tile=values.get("tile", ""),
                    app_hash=values.get("app_hash", ""),
                    business_role=values.get("business_role", ""),
                    system=values.get("system", ""),
                    client=values.get("client", ""),
                    language=values.get("language", ""),
                    connection_name=values.get("connection_name", ""),
                    expected=expected,
                    test_run=test_run,
                    notes=values.get("notes", ""),
                    row_number=row_number,
                )
            )

    if problems:
        raise ValueError(
            f"{path} has {len(problems)} problem(s):\n  - " + "\n  - ".join(problems)
        )
    if not cases:
        raise ValueError(f"{path} contains a header but no usable rows.")

    return cases
