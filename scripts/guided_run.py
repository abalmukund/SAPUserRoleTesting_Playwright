"""Drive a whole run from a front-end that must never see a password.

    python scripts/guided_run.py preflight
    python scripts/guided_run.py analyse --input PATH
    python scripts/guided_run.py run --input PATH [--mode auto] [--new-console]
    python scripts/guided_run.py summarise --report PATH

Every subcommand prints ONE JSON document on stdout, so a chat agent, a Power
Automate flow or a shell script can read it without parsing prose.

## Why this exists, and the line it holds

A conversational front-end wants to ask the user for everything a run needs. Most
of that is harmless -- which sheet, how many workers. Three of the answers are
the test users' password, the diagnostic user and its password. Those must not
travel through a chat: a transcript is stored, searchable and usually retained
by someone other than the person who typed it.

So this script never asks for them and never receives them. `run` launches the
suite with `FIORI_PROMPT=1`, and the suite asks *itself*, on the user's own
console, with echo off, once, in the parent process (`fiori/credentials.py`).
The front-end's job is to tell the user a window is about to open and what to
type into it. If the credentials are already in the environment or `.env`, the
prompt is skipped; nothing here changes that.

## What it decides

`analyse` reads the sheet with the suite's own loader and recommends a mode.
The thresholds are constants below, not magic numbers in the logic, and every
recommendation carries the reasoning so the front-end can show it.

    <= 25 rows                      sequential: not worth any machinery
    several users, none dominant    parallel, as few workers as get close to
                                    the best achievable finish time
    otherwise                       batches, sized so one batch is about 2 hours

Parallel is only recommended when it actually helps. A user is never split
across workers, so the busiest user is a hard floor on wall-clock time.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from fiori import credentials as creds  # noqa: E402
from fiori.cases import RoleCase, load_cases, partition_by_user  # noqa: E402
from fiori.result_csv import RESULT_COLUMNS  # noqa: E402

# --------------------------------------------------------------------- tuning

# Seconds one row takes, per worker. Measured on one large system and meant to
# be overridden: it varies with how slow the launchpad is.
SECONDS_PER_ROW = 65

# At or below this many rows, sequential is the right answer whatever the sheet.
SMALL_RUN_ROWS = 25

# More workers than this cost more in contention on the shared diagnostic user
# than they return. docs/large-campaigns.md has the reasoning.
MAX_WORKERS = 8

# A user holding more than this share of the rows makes parallel pointless:
# that user is a floor no number of workers gets under.
DOMINANT_USER_SHARE = 0.5

# Parallel must be at least this much faster than one process to be worth the
# extra browsers and the shared diagnostic user.
MIN_SPEEDUP = 1.5

# A batch is one process; keeping it to about two hours bounds what a crash or
# a dropped VPN can cost.
BATCH_SECONDS = 7200
MIN_BATCH, MAX_BATCH = 10, 100

# Worker counts within this fraction of the best achievable finish are treated
# as equivalent, and the smallest of them is chosen.
WORKER_TOLERANCE = 0.10

# The five observations the report exists to give.
OBSERVATIONS = (
    "Login_Check",
    "Fiori_App_execution",
    "Fiori_App_ID_executed",
    "Fiori_gateway_errorlog",
    "Authorisation check",
)

# Written by this script, skipped when collecting parts so a re-run cannot
# swallow its own output.
FINAL_PREFIX = "UserRole_Result_FINAL_"


def _natural(test_id: str) -> tuple:
    """Sort Test2 before Test10, which a plain string sort would not."""
    digits = "".join(ch for ch in test_id if ch.isdigit())
    return (int(digits) if digits else 0, test_id)


def _hours(seconds: float) -> float:
    return round(seconds / 3600, 2)


# ------------------------------------------------------------------- analysis


def _user_counts(selected: list[RoleCase]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for case in selected:
        counts[case.user] = counts.get(case.user, 0) + 1
    return counts


def _makespan(selected: list[RoleCase], workers: int, seconds_per_row: float) -> float:
    """Seconds until the slowest of `workers` finishes, under the real partition."""
    counts = _user_counts(selected)
    buckets = partition_by_user(selected, workers)
    return max((sum(counts.get(u, 0) for u in bucket) for bucket in buckets), default=0) * seconds_per_row


def recommend(selected: list[RoleCase], seconds_per_row: float = SECONDS_PER_ROW) -> dict:
    """Pick a mode and its size for the selected rows, and say why."""
    total = len(selected)
    counts = _user_counts(selected)
    users = len(counts)
    busiest = max(counts.values(), default=0)
    serial = total * seconds_per_row
    why: list[str] = []

    if total == 0:
        return {"mode": "none", "why": ["No row is selected: TestRun must be Y."]}

    if total <= SMALL_RUN_ROWS:
        why.append(f"{total} row(s) is a small run; one browser, in order, is simplest.")
        return {"mode": "sequential", "estimate_hours": _hours(serial), "why": why}

    floor = busiest * seconds_per_row
    if users >= 2 and busiest <= total * DOMINANT_USER_SHARE:
        ceiling = min(users, MAX_WORKERS)
        spans = {w: _makespan(selected, w, seconds_per_row) for w in range(2, ceiling + 1)}
        best = min(spans.values())
        workers = min(w for w, span in spans.items() if span <= best * (1 + WORKER_TOLERANCE))
        span = spans[workers]
        if serial / span >= MIN_SPEEDUP:
            why.append(
                f"{users} test users, the busiest holding {busiest} of {total} rows, so "
                f"parallel can help: {workers} workers finish in about {_hours(span)} h "
                f"against {_hours(serial)} h in one process."
            )
            why.append(
                f"A user is never split across workers, so {_hours(floor)} h (the busiest "
                "user alone) is the floor however many workers are added."
            )
            return {
                "mode": "parallel",
                "workers": workers,
                "estimate_hours": _hours(span),
                "serial_hours": _hours(serial),
                "why": why,
            }
        why.append(f"Parallel would be only {serial / span:.1f}x faster, under the {MIN_SPEEDUP}x needed.")
    elif users < 2:
        why.append("One test user: parallel splits by user, so there is nothing to split.")
    else:
        why.append(
            f"One user holds {busiest} of {total} rows ({busiest / total:.0%}); that user is a "
            "floor, so extra workers would mostly sit idle."
        )

    size = max(MIN_BATCH, min(MAX_BATCH, int(BATCH_SECONDS / seconds_per_row)))
    batches = -(-total // size)
    why.append(f"{batches} batch(es) of up to {size} rows: a crash then costs one batch, not the run.")
    return {
        "mode": "batches",
        "batch_size": size,
        "batches": batches,
        "estimate_hours": _hours(serial),
        "why": why,
    }


def analyse_input(path: Path, seconds_per_row: float = SECONDS_PER_ROW,
                  warn_about_credentials: bool = True) -> dict:
    """Read a sheet and describe it, without running anything."""
    path = Path(path)
    if not path.is_file():
        return {"ok": False, "error": f"input file not found: {path}"}
    try:
        cases = load_cases(path)
    except Exception as exc:  # the loader's own messages name the row and column
        return {"ok": False, "error": f"could not read the sheet: {exc}"}

    selected = [c for c in cases if c.should_run]
    counts = _user_counts(selected)
    warnings: list[str] = []

    # Duplicate TestIDs never get this far: the loader rejects them by row number,
    # because they key the result sheet, and that message is returned as the error.
    blank =[c.test_id for c in selected if not c.url or not (c.app_id or c.app_name)]
    if blank:
        warnings.append(f"{len(blank)} selected row(s) lack a URL or an app name/ID (first: {blank[:5]}).")
    carried = creds.sheet_sources(cases)
    if carried and warn_about_credentials:
        warnings.append(
            f"The sheet itself carries credentials ({', '.join(sorted(carried))}). Remove those "
            "columns: a sheet should be a test matrix, not a password file, and it will be "
            "stored wherever it is uploaded."
        )

    plan = recommend(selected, seconds_per_row)
    if plan.get("estimate_hours", 0) > 24:
        warnings.append(f"Estimated {plan['estimate_hours']} h in total; confirm that is intended.")

    return {
        "ok": True,
        "input": str(path),
        "rows_total": len(cases),
        "rows_selected": len(selected),
        "users": len(counts),
        "busiest_user_rows": max(counts.values(), default=0),
        "apps": len({c.app_id or c.app_name for c in selected}),
        "seconds_per_row": seconds_per_row,
        "plan": plan,
        "warnings": warnings,
    }


# ------------------------------------------------------------------ preflight


def preflight() -> dict:
    """Is this machine ready? Booleans only: no value is ever read out."""
    checks: dict[str, object] = {"python": sys.version.split()[0], "python_ok": sys.version_info >= (3, 11)}
    for module in ("playwright", "pytest", "dotenv"):
        checks[f"module_{module}"] = importlib.util.find_spec(module) is not None

    chromium = False
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            chromium = Path(p.chromium.executable_path).exists()
    except Exception:
        chromium = False
    checks["chromium_installed"] = chromium
    checks["dotenv_file"] = (PROJECT_ROOT / ".env").is_file()
    # Which credentials would NOT need a prompt. Names and presence only.
    checks["credentials_in_environment"] = {
        name: bool(os.environ.get(name))
        for name in (creds.TEST_PASSWORD_ENV, creds.SUPER_USER_ENV, creds.SUPER_PASSWORD_ENV)
    }
    problems = []
    if not checks["python_ok"]:
        problems.append("Python 3.11 or newer is required.")
    for module in ("playwright", "pytest", "dotenv"):
        if not checks[f"module_{module}"]:
            problems.append(f"Missing package '{module}': pip install -r requirements.txt")
    if checks["module_playwright"] and not chromium:
        problems.append("Chromium is not installed: python -m playwright install chromium")
    return {"ok": not problems, "checks": checks, "problems": problems}


# --------------------------------------------------------- collecting results


def _read_part(path: Path) -> tuple[list[dict], list[str]]:
    """Rows of one report part, back-filled to the full layout. Plus problems."""
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        if "TestID" not in header:
            return [], [f"{path.name}: no TestID column, skipped"]
        unknown = [h for h in header if h not in RESULT_COLUMNS]
        if unknown:
            return [], [f"{path.name}: unrecognised column(s) {unknown[:3]}, skipped"]
        rows = [{col: (row.get(col) or "") for col in RESULT_COLUMNS} for row in reader]
    return rows, []


def collect_reports(output_dir: Path, since: float, session: str, expected: list[str],
                    users: dict[str, str] | None = None) -> dict:
    """Merge every report written since `since` into one sheet.

    Parts come from whichever mode ran: one file for sequential, one per batch,
    one per worker. Where a TestID appears twice the later-written part wins,
    which is the right reading of a batch that was re-run.
    """
    output_dir = Path(output_dir)
    parts = sorted(
        (p for p in output_dir.glob("UserRole_Result_*.csv")
         if not p.name.startswith(FINAL_PREFIX) and p.stat().st_mtime >= since),
        key=lambda p: p.stat().st_mtime,
    )
    merged: dict[str, dict] = {}
    problems: list[str] = []
    overwritten = 0
    for part in parts:
        rows, issues = _read_part(part)
        problems.extend(issues)
        for row in rows:
            if row["TestID"] in merged:
                overwritten += 1
            merged[row["TestID"]] = row

    # Reconcile with what was asked for. Anything else in the output folder that
    # was written during the run (another run's report, a leftover appended
    # file) is not this run's result and must not inflate it.
    wanted = set(expected)
    unexpected = sorted(set(merged) - wanted, key=_natural) if wanted else []
    for key in unexpected:
        del merged[key]
    if unexpected:
        problems.append(
            f"{len(unexpected)} row(s) in the output folder were not part of this run and were left "
            f"out (first: {unexpected[:5]}). Another run may be writing to the same folder."
        )
    wrong_user: list[str] = []
    if users:
        for key, row in merged.items():
            asked, got = users.get(key, ""), (row.get("Test User ID") or "").strip()
            if asked and got and asked.lower() != got.lower():
                wrong_user.append(key)
        if wrong_user:
            problems.append(
                f"{len(wrong_user)} row(s) report a different test user than the sheet "
                f"(first: {sorted(wrong_user, key=_natural)[:5]}): the result may belong to another run."
            )

    ordered = [merged[key] for key in sorted(merged, key=_natural)]
    final = output_dir / f"{FINAL_PREFIX}{session}.csv"
    if ordered:
        with final.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(RESULT_COLUMNS))
            writer.writeheader()
            writer.writerows(ordered)

    missing = sorted(set(expected) - set(merged), key=_natural)
    if overwritten:
        problems.append(f"{overwritten} TestID(s) appeared in more than one part; the latest was kept.")
    return {
        "report": str(final) if ordered else "",
        "parts": [p.name for p in parts],
        "rows": len(ordered),
        "missing_count": len(missing),
        "missing_first": missing[:20],
        "unexpected_count": len(unexpected),
        "wrong_user_count": len(wrong_user),
        "problems": problems,
    }


def collect_su53_logs(bases: list[Path], since: float, session: str, out_dir: Path,
                      publish_to: Path | None = None) -> dict:
    """Zip the per-user SU53 logs written during this run (see fiori/su53_log.py).

    Looks in every folder screenshots may have gone to, because a shared folder that
    became unreachable falls back to the local one. Nothing is zipped, and no file is
    made, when no user was denied with a qualifying return code.
    """
    import zipfile

    found: list[tuple[Path, str]] = []
    for base in {Path(b) for b in bases if b}:
        root = base / "su53_logs"
        if not root.is_dir():
            continue
        for path in root.rglob("SU53_*"):
            if path.suffix in (".csv", ".txt") and path.stat().st_mtime >= since:
                found.append((path, str(path.relative_to(root))))
    if not found:
        return {"zip": "", "files": 0, "users": [], "published": ""}

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"SU53_logs_{session}.zip"
    seen: set[str] = set()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, arcname in sorted(found, key=lambda item: item[1]):
            if arcname in seen:
                continue
            seen.add(arcname)
            archive.write(path, arcname)
    users = sorted({Path(name).stem[len("SU53_"):] for name in seen})
    info = {"zip": str(target), "files": len(seen), "users": users, "published": ""}
    if publish_to:
        # The shared (or chosen) folder is where the team looks; the copy in
        # Output/ stays so the portal can serve it without reaching the share.
        try:
            folder = Path(publish_to) / "su53_logs"
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(target, folder / target.name)
            info["published"] = str(folder / target.name)
        except OSError as exc:
            info["publish_error"] = str(exc)[:200]
    return info


def summarise_report(path: Path) -> dict:
    """Counts per observation, and which rows failed. Observations, not verdicts."""
    path = Path(path)
    if not path.is_file():
        return {"ok": False, "error": f"report not found: {path}"}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    counts = {col: {} for col in OBSERVATIONS}
    for row in rows:
        for col in OBSERVATIONS:
            value = (row.get(col) or "").strip() or "(blank)"
            counts[col][value] = counts[col].get(value, 0) + 1
    failing = [r["TestID"] for r in rows if any((r.get(c) or "").strip() == "Failed" for c in OBSERVATIONS)]
    return {
        "ok": True,
        "report": str(path),
        "rows": len(rows),
        "counts": counts,
        "rows_with_a_failed_observation": len(failing),
        "first_failing_test_ids": sorted(failing, key=_natural)[:20],
        "reading": (
            "These are observations, not verdicts. For a user who should be denied, 'Failed' is the "
            "evidence being looked for; 'Not Executed' means the step could not run and is not a pass."
        ),
    }


# ------------------------------------------------------------------------ run


def build_command(plan: dict, override_mode: str = "auto", workers: int = 0, size: int = 0) -> list[str]:
    """The `run.py` invocation for a plan, with any user override applied."""
    mode = plan["mode"] if override_mode == "auto" else override_mode
    base = [sys.executable, str(PROJECT_ROOT / "run.py")]
    if mode == "parallel":
        return [*base, "parallel", "--workers", str(workers or plan.get("workers") or 4)]
    if mode == "batches":
        return [*base, "batches", "--size", str(size or plan.get("batch_size") or MAX_BATCH)]
    return [*base, "sequential"]


def run(args: argparse.Namespace) -> dict:
    analysis = analyse_input(Path(args.input), args.seconds_per_row)
    if not analysis["ok"]:
        return analysis
    plan = analysis["plan"]
    if plan["mode"] == "none":
        return {"ok": False, "error": "No row is selected: set TestRun to Y on the rows to run.", "analysis": analysis}

    headed = bool(getattr(args, "headed", False))
    mode = args.mode
    note = ""
    if headed and (plan["mode"] if mode == "auto" else mode) == "parallel":
        # Several visible windows fight over focus and defeat the point of watching.
        mode, note = "sequential", "Watching the browser runs one row at a time, so this will take longer."
    command = build_command(plan, mode, args.workers, args.size)
    session = datetime.now().strftime("%Y%m%d-%H%M%S")
    # Shown as `run.py <mode> ...`: the interpreter path is noise and machine-specific.
    shown = [Path(command[1]).name, *command[2:]]
    outcome = {"ok": True, "session": session, "command": shown, "analysis": analysis,
               "headed": headed, "note": note}
    if args.dry_run:
        outcome["dry_run"] = True
        return outcome

    # The input path and the prompt switch travel in the environment. No
    # credential is placed there: if the user has none stored, the suite asks.
    # --no-prompt (unattended service): never ask, and give the child no
    # stdin, so a missing credential fails fast instead of hanging in getpass.
    no_prompt = getattr(args, "no_prompt", False)
    env = {**os.environ, "FIORI_INPUT_FILE": str(Path(args.input).resolve()),
           "FIORI_PROMPT": "0" if no_prompt else "1"}
    if headed:
        # pytest reads PYTEST_ADDOPTS in every process it starts, so this reaches
        # the parallel and batch children without changing either runner.
        extra = "--headed" + (f" --slowmo {int(args.slowmo)}" if getattr(args, "slowmo", 0) else "")
        env["PYTEST_ADDOPTS"] = " ".join(filter(None, [os.environ.get("PYTEST_ADDOPTS", ""), extra]))
    flags = subprocess.CREATE_NEW_CONSOLE if (args.new_console and sys.platform == "win32") else 0
    started = time.time()
    code = subprocess.call(command, cwd=PROJECT_ROOT, env=env, creationflags=flags,
                           stdin=subprocess.DEVNULL if no_prompt else None)

    chosen = [c for c in load_cases(Path(args.input)) if c.should_run]
    selected = [c.test_id for c in chosen]
    collected = collect_reports(PROJECT_ROOT / "Output", started - 2, session, selected,
                                users={c.test_id: c.user for c in chosen})
    outcome["child_exit_code"] = code  # non-zero is normal: failed observations fail tests
    try:
        from fiori.config import FioriConfig

        shared = FioriConfig().screenshot_dir
    except Exception:  # noqa: BLE001 - the logs are a bonus; never fail the run over them
        shared = None
    outcome["su53_logs"] = collect_su53_logs(
        [PROJECT_ROOT / "Output", *([shared] if shared else [])], started - 2, session, PROJECT_ROOT / "Output",
        publish_to=shared,
    )
    outcome["collected"] = collected
    if collected["report"]:
        outcome["summary"] = summarise_report(Path(collected["report"]))
    else:
        outcome["ok"] = False
        outcome["error"] = "The run produced no report rows."
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="guided_run.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("preflight", help="check this machine is ready")

    a = sub.add_parser("analyse", help="read a sheet and recommend a plan")
    a.add_argument("--input", required=True)
    a.add_argument("--seconds-per-row", type=float, default=SECONDS_PER_ROW)

    r = sub.add_parser("run", help="launch the suite and collect one result sheet")
    r.add_argument("--input", required=True)
    r.add_argument("--mode", choices=("auto", "sequential", "batches", "parallel"), default="auto")
    r.add_argument("--workers", type=int, default=0)
    r.add_argument("--size", type=int, default=0)
    r.add_argument("--seconds-per-row", type=float, default=SECONDS_PER_ROW)
    r.add_argument("--new-console", action="store_true",
                   help="open a console window for the password prompt (Windows)")
    r.add_argument("--headed", action="store_true", help="show the browser window (runs one row at a time)")
    r.add_argument("--slowmo", type=int, default=0, help="with --headed, pause this many ms between actions")
    r.add_argument("--no-prompt", action="store_true",
                   help="unattended: never ask for a password (credentials must be in the environment)")
    r.add_argument("--dry-run", action="store_true", help="show the plan and the command; run nothing")
    r.add_argument("--result-json", default="", help="also write the JSON here")

    s = sub.add_parser("summarise", help="count a result sheet's observations")
    s.add_argument("--report", required=True)

    args = parser.parse_args(argv)
    if args.command == "preflight":
        result = preflight()
    elif args.command == "analyse":
        result = analyse_input(Path(args.input), args.seconds_per_row)
    elif args.command == "run":
        result = run(args)
    else:
        result = summarise_report(Path(args.report))

    text = json.dumps(result, indent=2)
    if getattr(args, "result_json", ""):
        Path(args.result_json).write_text(text, encoding="utf-8")
    print(text)
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
