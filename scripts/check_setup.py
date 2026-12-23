"""Check this machine can run the suite, before you spend a minute per row finding out.

Run this first on a new machine:

    python scripts/check_setup.py

It checks, in the order things actually fail: Python version, dependencies,
the Chromium build, the input file and its contents, where output will go, and
whether the SAP host answers. Nothing here logs into SAP or needs credentials
beyond what the input file already holds, and it prints no passwords.

Exit code is 0 when everything required passes, 1 otherwise, so it can gate a
pipeline. Warnings do not fail it.
"""

from __future__ import annotations

import os
import shutil
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

OK = "  OK  "
WARN = " WARN "
FAIL = " FAIL "

_failures: list[str] = []
_warnings: list[str] = []


def report(status: str, label: str, detail: str = "") -> None:
    print(f"[{status}] {label}" + (f"\n         {detail}" if detail else ""))
    if status == FAIL:
        _failures.append(label)
    elif status == WARN:
        _warnings.append(label)


def section(title: str) -> None:
    print(f"\n--- {title}")


def check_python() -> None:
    section("Python")
    major, minor = sys.version_info[:2]
    version = f"{major}.{minor}.{sys.version_info[2]}"
    if (major, minor) >= (3, 10):
        report(OK, f"Python {version}")
    else:
        # The code uses `X | None` annotations at runtime in dataclass fields.
        report(FAIL, f"Python {version} is too old", "Python 3.10 or newer is required.")


def check_dependencies() -> None:
    section("Dependencies")
    for module, package in (
        ("playwright", "playwright"),
        ("pytest", "pytest"),
        ("pytest_playwright", "pytest-playwright"),
        ("dotenv", "python-dotenv"),
    ):
        try:
            __import__(module)
            report(OK, package)
        except ImportError:
            report(FAIL, f"{package} is not installed", "Run: pip install -r requirements.txt")
    if sys.platform == "win32":
        try:
            __import__("pywinauto")
            report(OK, "pywinauto (answers the certificate box in headed runs)")
        except ImportError:
            report(WARN, "pywinauto is not installed",
                   "Headed runs will stop at the certificate box. Run: pip install -r requirements.txt")


def check_browser() -> None:
    section("Browser")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        report(FAIL, "Chromium not checked", "playwright is not installed.")
        return

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            version = browser.version
            browser.close()
        report(OK, f"Chromium launches (version {version})")
    except Exception as exc:
        report(
            FAIL,
            "Chromium will not launch",
            f"{str(exc).splitlines()[0]}\n         Run: python -m playwright install chromium",
        )


def _ids(label: str, cases: list) -> str:
    """Name the cases, collapsed to first..last once there are many.

    A multi-thousand-row matrix printed every TestID here -- tens of kilobytes, which
    buried every other line this script exists to show.
    """
    ids = [case.test_id for case in cases]
    if len(ids) <= 12:
        return f"{label}{', '.join(ids)}"
    return f"{label}{ids[0]} .. {ids[-1]} ({len(ids)} rows)"


def check_credentials(cases: list) -> None:
    """Can this run log in at all?

    Worth its own check now that credentials are not in the input sheet: it is
    the most likely thing to be unset, and the symptom without it is a failed
    logon on case 1, which in the report looks exactly like a wrong password or
    a locked account.

    Reports sources, never values. Being promptable counts as configured --
    that is a supported way to run, not a gap.
    """
    section("Credentials")
    from fiori import credentials as creds
    from fiori.config import CONFIG

    resolved = creds.from_config(CONFIG)
    sources = dict(resolved.sources)
    sources.update(creds.sheet_sources(cases))

    if sources:
        report(
            OK,
            "Configured: " + ", ".join(f"{k}={v}" for k, v in sorted(sources.items())),
        )
    if any(source == "input sheet" for source in sources.values()):
        report(
            WARN,
            "The input sheet still holds credentials",
            "python scripts/strip_input_credentials.py writes a credential-free "
            "copy, and reports whether one .env value covers every row.",
        )

    if not cases:
        return

    gaps = sorted(resolved.missing(cases) - set(sources))
    if not gaps:
        return

    if CONFIG.prompt_credentials and creds.can_prompt():
        report(
            OK,
            f"Will prompt for: {', '.join(gaps)}",
            "FIORI_PROMPT is set, so these are asked once per run, before the "
            "browser starts. Put them in .env instead for a scheduled run.",
        )
    else:
        report(
            FAIL,
            f"No source for: {', '.join(gaps)}",
            "Set FIORI_SUPER_USER, FIORI_SUPER_PASSWORD and "
            "FIORI_DEFAULT_TEST_PASSWORD in .env, or run with FIORI_PROMPT=1 "
            "to be asked for them once.",
        )


def check_input_file() -> list:
    section("Input file")
    from fiori.config import CONFIG

    path = CONFIG.input_file
    if not path.is_file():
        example = PROJECT_ROOT / "Input" / "UserRole_Input.example.csv"
        report(
            FAIL,
            f"No input file at {_rel(path)}",
            f"Copy {_rel(example)} to {_rel(path)} and fill in your own rows.",
        )
        return []

    try:
        from fiori.cases import load_cases

        cases = load_cases(path)
    except Exception as exc:
        report(FAIL, f"{_rel(path)} could not be read", str(exc).splitlines()[0])
        return []

    report(OK, f"{_rel(path)} parsed: {len(cases)} row(s)")

    selected = [case for case in cases if case.should_run]
    held = [case for case in cases if not case.should_run]
    if selected:
        report(
            OK,
            f"TestRun selects {len(selected)} of {len(cases)} row(s)",
            _ids("Running:   ", selected)
            + ("\n         " + _ids("Held back: ", held) if held else ""),
        )
    else:
        report(
            FAIL,
            "No rows are selected to run",
            "Every row's TestRun column is blank or not 'Y'. "
            f"Set TestRun=Y on the rows you want in {_rel(path)}.",
        )

    hosts = sorted({case.base_url for case in selected if case.base_url})
    report(OK, f"System(s) under test: {', '.join(hosts) or 'none declared'}")

    # A row whose credentials are still the example placeholders fails at logon
    # a minute into the run, which is a slow way to learn you forgot to edit a
    # row. "<password>" is what the shipped example actually contains, so it
    # matters most; the others are what people tend to type instead.
    markers = ("<password>", "placeholder", "changeme", "xxxx", "password123")
    placeholders = [
        case.test_id
        for case in cases
        if any(
            marker in value.lower()
            for value in (case.password, case.super_password)
            for marker in markers
        )
        or case.user.upper() in {"TESTUSER", "SUPERUSER"}
    ]
    if placeholders:
        report(
            WARN,
            "Some rows still hold example placeholders, not real credentials",
            f"Rows: {', '.join(placeholders)}\n"
            f"         These will fail at logon. Edit {_rel(path)}.",
        )
    return cases


def check_output_locations() -> None:
    section("Output locations")
    from fiori.config import CONFIG

    if CONFIG.result_timestamp:
        example = CONFIG.resolved_result_file("<run-id>")
        report(OK, f"Report      -> {_rel(example)}", "a new file per execution")
    else:
        report(
            OK,
            f"Report      -> {_rel(CONFIG.result_file)}",
            "fixed filename (FIORI_RESULT_TIMESTAMP=false); each run "
            + ("appends to it" if CONFIG.result_append else "replaces it"),
        )
    report(OK, f"Evidence    -> {_rel(CONFIG.evidence_dir)}")

    target = CONFIG.screenshot_dir or CONFIG.result_file.parent
    configured = CONFIG.screenshot_dir is not None
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".setup-probe.tmp"
        probe.write_text("probe", encoding="utf-8")
        probe.unlink()
        report(OK, f"Screenshots -> {target}")
    except OSError as exc:
        # Not fatal: the suite falls back to the local folder at run time.
        report(
            WARN,
            f"Screenshots directory is not writable: {target}",
            f"{exc.strerror or exc}\n"
            f"         The run will fall back to {_rel(CONFIG.result_file.parent)}. "
            + ("Check FIORI_SCREENSHOT_DIR in .env." if configured else ""),
        )

    if not (PROJECT_ROOT / ".env").is_file():
        report(
            WARN,
            "No .env file",
            "Defaults will be used. Copy .env.example to .env to change output "
            "paths, timeouts, or the SU53 clock offset.",
        )


def check_connectivity(cases: list) -> None:
    section("Connectivity")
    if not cases:
        report(WARN, "Not checked", "No input rows to take a host from.")
        return

    for base_url in sorted({case.base_url for case in cases if case.base_url}):
        parsed = urlparse(base_url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if not host:
            report(WARN, f"Could not read a hostname from {base_url}")
            continue
        try:
            with socket.create_connection((host, port), timeout=10):
                report(OK, f"{host}:{port} reachable")
        except OSError as exc:
            report(
                FAIL,
                f"{host}:{port} is not reachable",
                f"{exc}\n         Check VPN, the URL in the input file, and the port.",
            )


def check_offline_tests() -> None:
    section("Offline self-test")
    if shutil.which("python") is None and not sys.executable:
        report(WARN, "Not run")
        return
    report(
        OK,
        "Run the offline tests to confirm the install",
        'python -m pytest -k "sap_parse or cases or result_csv or time_window" -q',
    )


def _rel(path: Path) -> str:
    """Project-relative where possible, so output is the same on any machine."""
    try:
        return str(Path(path).resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def main() -> int:
    print(f"UserRoleTesting setup check\nProject root: {PROJECT_ROOT}")

    check_python()
    check_dependencies()
    # Everything below imports fiori.*, so stop if the imports cannot work.
    if _failures:
        print("\nStopping: fix the above before the rest can be checked.")
        return 1

    check_browser()
    cases = check_input_file()
    check_credentials(cases)
    check_output_locations()
    if os.getenv("FIORI_SKIP_CONNECTIVITY", "").strip().lower() not in {"1", "true", "yes"}:
        check_connectivity(cases)
    check_offline_tests()

    print()
    if _failures:
        print(f"{len(_failures)} problem(s) must be fixed:")
        for item in _failures:
            print(f"  - {item}")
        return 1

    if _warnings:
        print(f"Ready to run, with {len(_warnings)} warning(s):")
        for item in _warnings:
            print(f"  - {item}")
    else:
        print("Ready to run.")
    print("\nNext: python -m pytest tests/test_user_role_authorization.py -k Test1 -q -s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
