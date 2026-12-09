"""Refuse to let real system or user data reach the repository.

    python scripts/scan_for_internal_data.py            # scan tracked files
    python scripts/scan_for_internal_data.py --staged   # scan what git has staged
    python scripts/scan_for_internal_data.py --install-hook

Exit code 0 means clean, 1 means something was found. Wire it into a pre-commit
hook with `--install-hook` and a commit that would publish a hostname, a UNC
share path or a real-looking account ID fails before it exists.

## Why a scanner and not a scrubber

A scrubber would invite the opposite habit: paste the real matrix in, clean it
up afterwards, hope the cleanup was complete. By then the data is in the commit
history, where "cleaned up" means a rewrite and a force-push, and the copy on
whoever's laptop pulled first stays real. Refusing the paste is the only version
of this that works.

## What it looks for

Shapes, not a list of your organisation's names -- a list only catches the
organisation that wrote the list.

  * hostnames with a real TLD, excluding the reserved example/test/invalid ones
  * UNC paths to anything but `example.net`
  * SAP application-server instance names (`<host>_<SID>_<nn>`)
  * credentials in a file that is not `.env`

Reserved names from RFC 2606 and RFC 6761 -- `example.com`, `example.net`,
`example.org`, `*.test`, `*.invalid`, `*.localhost` -- can never resolve to a
real host, which is exactly what makes them the right placeholders. Anything
else in a hostname position is assumed real.

False positives are possible and are meant to be: add a narrower pattern or
rename the placeholder rather than widening the allow-list, because every entry
you add is a shape this will never catch again.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Reserved for documentation and testing: guaranteed never to be a real host.
PLACEHOLDER_HOSTS = (
    "example.com",
    "example.net",
    "example.org",
    "example.invalid",
    ".test",
    ".invalid",
    ".localhost",
    "localhost",
    "127.0.0.1",
)

# Hosts that are legitimately real and public: documentation and package sources
# the README and comments cite. Narrow on purpose.
ALLOWED_REAL_HOSTS = (
    "docs.pytest.org",
    "playwright.dev",
    "github.com",
    "pypi.org",
    "help.sap.com",
    "launchpad.support.sap.com",
    "api.sap.com",
    "ui5.sap.com",
    "sapui5.hana.ondemand.com",
    "s4hana.cloud.sap",  # SAP's own documentation placeholder, my123456.*
    "www.rfc-editor.org",
    "claude.com",
    "docs.python.org",
)

# Three separate checks rather than one clever pattern, because the first
# attempt at one -- any dotted name ending in 2+ letters -- reported 209
# findings on this repository and every one was a Python attribute chain
# (`sys.stdin.isatty` reads as a host in `.isatty`). A scanner that is wrong
# 209 times out of 209 gets switched off, so each check now needs real context.

# 1. A URL. Anything that is not a reserved placeholder is assumed real.
URL_HOST = re.compile(r"https?://([a-z0-9][a-z0-9.-]*[a-z0-9])", re.IGNORECASE)

# 2. A UNC path: \\server\share.
UNC = re.compile(r"\\\\([a-z0-9][a-z0-9.-]*)", re.IGNORECASE)

# 3. A bare fully-qualified name in prose, which is how a hostname usually
# leaks into a comment. Only counted when the last label is a suffix that
# organisations actually end their names with -- dropping two-letter country
# codes on purpose, because `sap.app.id` and `fin.co.manage` are SAP namespaces
# and the URL check still catches a .de or .uk host where it matters.
STRICT_SUFFIXES = (
    "com", "net", "org", "edu", "gov", "mil", "int", "biz", "info",
    "io", "dev", "app", "cloud", "local", "lan", "corp", "internal", "intranet",
)
# The trailing lookahead stops the pattern claiming a prefix of a longer name:
# without it `my123456.s4hana.cloud.sap` is reported as `...cloud`, which is not
# a host anybody wrote and sends the reader looking for the wrong string.
BARE_HOST = re.compile(
    r"\b([a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+\.(" + "|".join(STRICT_SUFFIXES) + r"))\b"
    r"(?!\.[a-z])",
    re.IGNORECASE,
)

# A name with no dot in it -- `\\SERVER\Share`, `https://host:8011` -- is a
# placeholder in practice, with one exception worth keeping: real machine names
# usually carry a number (fileserver08, sapprd01), and those are exactly the ones
# that leak. So a single label counts as real only if it has a digit in it.
HAS_DIGIT = re.compile(r"\d")
# host_SID_nn, as SU53 and SM51 print an application server instance.
AS_INSTANCE = re.compile(r"\b[a-z0-9][a-z0-9-]{2,}_[A-Z0-9]{3}_\d{2}\b")
# A password with a value, outside .env. Catches a committed credential whether
# it is Python, CSV or YAML.
SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)\b\s*[=:]\s*['\"]?([^\s'\",;]{4,})"
)
# Values that are obviously not a real secret.
SECRET_PLACEHOLDERS = {
    "", "none", "null", "empty", "blank", "changeme", "xxx", "xxxx", "yourpassword",
    "placeholder", "redacted", "example", "secret", "password", "pw", "sp", "s",
    "test", "testing", "dummy", "fake", "not-a-real-password", "hunter2",
}

TEXT_SUFFIXES = {
    ".py", ".md", ".txt", ".ini", ".csv", ".cfg", ".toml", ".yml", ".yaml",
    ".json", ".example", ".cmd", ".sh", ".bat",
}

# Scanned as data, never as configuration: .env is the one file that is supposed
# to hold real values, and it is gitignored.
SKIP_NAMES = {".env"}

# Per file, in the grouped report. Enough to see what kind of thing was found
# without reprinting a data file back at you.
EXAMPLES_PER_FILE = 3
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "evidence", "artifacts", ".venv"}


class Finding(tuple):
    """(path, line number, what, the offending text)."""


def _looks_like_a_real_password(value: str) -> bool:
    """Whether a value assigned to something password-shaped is a real secret.

    The first version of this flagged every line that merely *mentioned* a
    password -- `password = case.password`, `assert "secret" in text` -- and
    buried its own signal. So the test is now on the value, not the keyword: a
    real password is long and mixes character classes, while the stand-ins that
    fill a test suite ("pw", "sp", "secret") do neither.

    Deliberately not entropy: the point is to be explainable when it fires, and
    "8+ characters with mixed case or punctuation" is something a reader can
    check against their own line.
    """
    if len(value) < 8:
        return False
    if value.lower() in SECRET_PLACEHOLDERS:
        return False
    # A reference, a format placeholder or an environment variable name.
    if value.startswith(("$", "%", "{", "<", "os.", "self.", "case.", "config.", "creds.")):
        return False
    if value.isupper() and "_" in value:
        return False
    if value.isidentifier() and value.islower():  # a variable, e.g. test_password
        return False
    classes = (
        any(c.islower() for c in value),
        any(c.isupper() for c in value),
        any(c.isdigit() for c in value),
        any(not c.isalnum() for c in value),
    )
    return sum(classes) >= 3


def _is_placeholder_host(host: str) -> bool:
    low = host.lower().rstrip(".")
    if "example" in low:
        return True
    if any(low == name or low.endswith(name) for name in PLACEHOLDER_HOSTS):
        return True
    if any(low == name or low.endswith("." + name) for name in ALLOWED_REAL_HOSTS):
        return True
    # Single label, no digits: a stand-in word, not a machine.
    return "." not in low and not HAS_DIGIT.search(low)


def scan_text(relative: str, text: str) -> list[Finding]:
    found: list[Finding] = []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()

        for host in URL_HOST.findall(line):
            if not _is_placeholder_host(host.split(":")[0]):
                found.append(Finding((relative, number, "URL host", host)))

        for host in UNC.findall(line):
            if not _is_placeholder_host(host):
                found.append(Finding((relative, number, "UNC share", host)))

        for host, _suffix in BARE_HOST.findall(line):
            if not _is_placeholder_host(host):
                found.append(Finding((relative, number, "hostname", host)))

        for match in AS_INSTANCE.finditer(line):
            if "example" in match.group(0).lower():
                continue
            found.append(Finding((relative, number, "AS instance", match.group(0))))

        for match in SECRET_ASSIGNMENT.finditer(stripped):
            value = match.group(2).strip("'\"")
            if _looks_like_a_real_password(value):
                found.append(Finding((relative, number, "credential", f"{match.group(1)}={value[:2]}...")))
    return _deduplicate(found)


def _deduplicate(findings: list[Finding]) -> list[Finding]:
    """One finding per string per line, keeping the most specific description.

    A URL contains a bare hostname too, so `https://host.example.com/x` fired
    both checks and every count came out doubled -- "8348 URL host, 8348
    hostname" for 8,348 strings reads as 16,696 problems. The one with context
    is the more useful of the two, so it wins.
    """
    rank = {"URL host": 0, "UNC share": 0, "credential": 0, "AS instance": 0, "hostname": 1}
    best: dict[tuple[str, int, str], Finding] = {}
    for finding in findings:
        key = (finding[0], finding[1], finding[3])
        current = best.get(key)
        if current is None or rank.get(finding[2], 1) < rank.get(current[2], 1):
            best[key] = finding
    kept = set(id(finding) for finding in best.values())
    return [finding for finding in findings if id(finding) in kept]


def files_to_scan(staged: bool) -> list[Path]:
    if staged:
        out = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
            capture_output=True, text=True, cwd=PROJECT_ROOT,
        )
        names = [line.strip() for line in out.stdout.splitlines() if line.strip()]
        return [PROJECT_ROOT / name for name in names]

    found: list[Path] = []
    for path in sorted(PROJECT_ROOT.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(PROJECT_ROOT).parts):
            continue
        found.append(path)
    return found


HOOK = """#!/bin/sh
# Installed by scripts/scan_for_internal_data.py --install-hook
python scripts/scan_for_internal_data.py --staged || {
    echo
    echo "Commit refused: see the findings above."
    echo "Nothing is wrong with the scanner being wrong -- fix the data, or"
    echo "narrow the pattern in scripts/scan_for_internal_data.py."
    exit 1
}
"""


def install_hook() -> int:
    hooks = PROJECT_ROOT / ".git" / "hooks"
    if not hooks.is_dir():
        print("No .git/hooks directory -- run this inside a git clone.")
        return 2
    target = hooks / "pre-commit"
    target.write_text(HOOK, encoding="utf-8", newline="\n")
    target.chmod(0o755)
    print(f"Installed {target}")
    print("Every commit now scans its own staged files.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged", action="store_true", help="scan git's staged files")
    parser.add_argument("--install-hook", action="store_true", help="add a pre-commit hook")
    args = parser.parse_args()

    if args.install_hook:
        return install_hook()

    findings: list[Finding] = []
    scanned = 0
    for path in files_to_scan(args.staged):
        if not path.is_file() or path.name in SKIP_NAMES:
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        scanned += 1
        findings.extend(scan_text(path.relative_to(PROJECT_ROOT).as_posix(), text))

    if not findings:
        print(f"Clean: {scanned} file(s) scanned, nothing that looks like real "
              "system or account data.")
        return 0

    # Grouped, with a per-file cap. Printed flat, this reported 17,822 lines on
    # the working copy of an 8,419-row campaign -- every one of them a real URL
    # in a data file that is *supposed* to hold real URLs. A list that long says
    # nothing a reader can act on, and the useful statement is per file: which
    # files hold real data, what kind, and how much.
    by_file: dict[str, list[Finding]] = {}
    for finding in findings:
        by_file.setdefault(finding[0], []).append(finding)

    print(f"{len(findings)} finding(s) across {len(by_file)} of {scanned} "
          "scanned file(s):\n")

    for relative in sorted(by_file):
        hits = by_file[relative]
        kinds: dict[str, int] = {}
        for _path, _number, kind, _text in hits:
            kinds[kind] = kinds.get(kind, 0) + 1
        summary = ", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items()))
        print(f"  {relative}  ({summary})")
        for _path, number, kind, text in hits[:EXAMPLES_PER_FILE]:
            print(f"      line {number}: {kind}: {text}")
        if len(hits) > EXAMPLES_PER_FILE:
            print(f"      ... and {len(hits) - EXAMPLES_PER_FILE} more in this file")

    print("\nIn code and documentation: replace real values with reserved "
          "placeholders -- example.net, example.invalid, or a *.test name. Those "
          "can never resolve, which is why they are safe to publish.")
    print("In data files that are meant to hold real values (your input sheet, "
          "your reports): leave them alone and make sure they are gitignored. "
          "This list is then the answer to 'what must never be committed'.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
