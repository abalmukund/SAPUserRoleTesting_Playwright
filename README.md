# SAP Fiori user-role authorization testing (Playwright + Python)

Checks what a given SAP user is actually allowed to do in Fiori, one row of a
spreadsheet at a time, and collects the system's own evidence for each answer.

For every row it opens the Fiori launchpad as the test user, opens the app the
row names, then logs in as a diagnostic user and reads what SAP recorded:
**SU53** (failed authorization checks) and **/IWFND/ERROR_LOG** (OData gateway
errors), both scoped to the exact minutes the app was open.

That last part is the point. A screenshot of an app that did not load tells you
nothing about *why*; SU53 names the authorization object and field the user was
missing. The result is a report you can hand to whoever owns the roles.

```
pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env                                            # add credentials
cp Input/UserRole_Input.example.csv Input/UserRole_Input.csv     # add your rows
python run.py check                                              # verify setup
python run.py sequential
```

## Quick start on your own computer (web page, no command-line runs)

Everyone in the team can run the checks from their own machine; nothing is shared.

```
git clone <this repository>
cd <folder>
pip install -r requirements.txt -r requirements-web.txt
python -m playwright install chromium
python scripts/serve_portal.py
```

Leave that window **open** while you work: closing it stops the server and any
run in progress (a stopped run shows as "did not complete"; upload and start it
again). To keep it running even if you close the window, start it in the
background instead: `python scripts/portal_ctl.py start` (then `status` or
`stop`; the log is `portal_data/portal.log`). That survives closing the window,
not logging off or a reboot. A line saying no shared diagnostic account is set is normal for personal
use. Then open **http://127.0.0.1:8080**, download the sample sheet, fill it in
(including each test user's password in `Test Password`), upload it, check the
plan, type your diagnostic user ID and password, press **Start**, and download
the result sheet when it finishes. Passwords are used for that run only: the
uploaded sheet is deleted when the run ends and the diagnostic password is kept
in memory only. The page works on `127.0.0.1`, so it is reachable from your
machine only. Details and limits: [docs/portal.md](docs/portal.md). Prefer the
terminal? See [Run it](#run-it).

## Requirements

* Python 3.11+
* Network access to the Fiori launchpad and to SAP GUI for HTML (`/sap/bc/gui/sap/its/webgui`), which is how the diagnostic transactions are driven
* A **test user** per row, and one **diagnostic user** with SU53 and /IWFND/ERROR_LOG rights
* Chromium, installed by `playwright install`

## Configure

Two files, and the split is deliberate: one says *what* to test, the other says
*how to get in*. Only the second is a secret.

### `Input/UserRole_Input.csv` — what to test

One row per user-and-app combination. Start from
[the example](Input/UserRole_Input.example.csv).

| column | meaning |
| --- | --- |
| `TestID` | your identifier for the row; appears in the report and in evidence paths |
| `TestRun` | `Y` runs the row. Blank or `N` holds it back |
| `Test User ID` | the user to log in as |
| `Business role` | free text, carried through to the report |
| `System`, `Client` | free text, carried through to the report |
| `URL` | the launchpad URL, including `sap-client` if you need it |
| `Fiori App ID` | the app the row is about, e.g. `F2680`. Checked against what actually opened |
| `Fiori App Name` | the tile's display name, used to find it |
| `SearchAppName` | what to type into the App Finder, when the display name is ambiguous |

A tile name containing ` - ` is read as **title - subtitle**, because that is how
the launchpad renders it: two separate elements, which is why searching for the
whole string finds nothing. The title is what gets typed, and the name actually
used is written back to `SearchAppName` in the report. All dash variants count.
[docs/gotchas.md](docs/gotchas.md) has the mechanism — it is worth reading if a
row reports `Not Found` for an app you can see on screen.

The remaining columns are the report's own and can be left empty — the file and
the report share one column layout, so a report can be filtered down to its
failures and fed straight back in as an input sheet. See
[docs/large-campaigns.md](docs/large-campaigns.md).

Column names are matched through an alias table, so spacing and capitalisation
differences will not break the loader, and the file may be UTF-8 or a Windows
code page.

### `.env` — how to get in

Copy `.env.example`, which documents every setting. The three that matter:

| variable | what it is |
| --- | --- |
| `FIORI_DEFAULT_TEST_PASSWORD` | the password the test users share |
| `FIORI_SUPER_USER` | the diagnostic user that reads SU53 and the gateway log |
| `FIORI_SUPER_PASSWORD` | its password |

Each accepts alias spellings (`SUPER_USER`, `TEST_USER_PASSWORD`, …). If you
would rather not keep passwords in a file, leave them blank and run with
`FIORI_PROMPT=1` to be asked once per run.

A run with no password for one of its users **stops before opening a browser**,
rather than reporting logon failures that are really configuration errors.

> The input sheet holds no passwords, but it does name real users and internal
> URLs. `Input/` is gitignored for that reason.

## Run it

| command | what it does |
| --- | --- |
| `python run.py sequential` | one browser, one row at a time, in order |
| `python run.py parallel --workers 8` | one process per group of test users |
| `python run.py batches --size 100` | sequential, in resumable chunks |
| `python run.py list` | what would run, and how it would partition |
| `python run.py check` | verify this machine, open nothing |

Anything after the mode is passed through to pytest:

```
python run.py sequential -k Test1-                  one row
python run.py sequential -k TESTUSER1-              every row for one user
python run.py sequential --headed --slowmo 300      watch it work
python run.py parallel --workers 8 --dry-run        show the partition, run nothing
python run.py batches --size 100 --from 4           restart at batch 4
```

**Start with `sequential`.** Use `parallel` when wall-clock matters — it
partitions by *test user*, not by row, because the diagnostics are read per user
over a time window and two workers sharing a user would attribute each other's
failures to the wrong row. Use `batches` on a system that gets flaky over long
sessions.

### Choosing a mode

| | `sequential` | `batches` | `parallel` |
| --- | --- | --- | --- |
| processes | one | one at a time | one per worker |
| if it dies | lose the rows in flight | lose one batch | lose one worker's rows |
| wall clock | rows x per-row time | the same, plus startup per batch | bounded by the **busiest single user** |
| use it for | a first run, a handful of rows, anything you are debugging | long runs on a flaky system | a full matrix when time matters |

Two limits are worth knowing before you reach for `parallel`. A test user is
never split across workers, so the busiest user is a hard floor on wall clock —
`python run.py list` prints the per-user counts and names that floor. And the
workers share one diagnostic super user, so raising `--workers` past roughly 8
tends to cost more in contention than it returns;
[docs/large-campaigns.md](docs/large-campaigns.md) has the arithmetic.

### Headless, or with a browser you can watch

The browser is **headless by default** — nothing is drawn on screen. That is
what you want for a full run, over a remote session, or on a build agent.

| command | what you see |
| --- | --- |
| `python run.py sequential` | nothing drawn; the default |
| `python run.py sequential --headed` | a real browser window |
| `python run.py sequential --headed --slowmo 300` | a window, each action 300 ms apart |

`--headed` and `--slowmo` come from `pytest-playwright`, so they work with any
mode — but a headed `parallel` run opens one window per worker and they fight
over focus. Watch a run with `sequential`, ideally narrowed with `-k` to the row
you care about:

```
python run.py sequential -k Test42- --headed --slowmo 300
```

The trailing `-` in `-k Test42-` matters: without it `Test42` also matches
`Test420`.

A run that is interrupted — or a laptop that is closed — loses at most the rows
in flight, because each row is appended to the report as it completes:

```
python scripts/stop_campaign.py       stop, and say where it got to
python scripts/resume_campaign.py     write the rows that are left as a new sheet
```

## What you get

**`Output/UserRole_Result.csv`** — one row per case, in the input's own column
layout, with five observations and a screenshot path for each failure:

| column | reads |
| --- | --- |
| `Login_Check` | did the test user get into the launchpad |
| `Fiori_App_execution` | did the row's app open and run cleanly |
| `Fiori_App_ID_executed` | was the app that opened the one the row declared |
| `Fiori_gateway_errorlog` | were there gateway error-log entries in the window |
| `Authorisation check` | did SU53 record a failed authorization check |

Each is `Passed`, `Failed` or `Not Executed`, and each is **an observation, not
a verdict against an expectation**. For a row you expect to be denied, `Failed`
is the evidence you went looking for. `Not Executed` means the step genuinely
could not run, which is a different thing from passing.

### Which checks run when

A step that could not run reports `Not Executed` rather than inheriting a
`Passed` it did not earn, so what happened earlier in a row decides what is
reported later:

| what happened | app opens | App ID | SU53 + Gateway |
| --- | --- | --- | --- |
| login failed | `Not Executed` | `Not Executed` | `Not Executed` — there was no session |
| tile / app not found | `Not Found`, with a screenshot | `Not Executed` | `Not Executed` — the app never started, so the server was never asked |
| app would not open | `Failed`, with a screenshot | `Not Executed` | **both run** — navigation reached the backend, and what stopped it may be exactly what SU53 recorded |
| app opened | `Passed` | always checked | both run |

The one that surprises people is row three: a row that failed to open still has
its authorization diagnostics read. That is deliberate — an app that would not
open because of a missing authorization is precisely the case where SU53 has the
answer.

`Fiori_App_ID_executed` is checked on **every** row that opened, by asking the
shell's own **About** dialog what is running. A mismatch is `Failed` with a
screenshot. If a dialog blocks the About menu, that is also `Failed` with a
screenshot, rather than a pass on an unverified app.

**`evidence/<run-id>/<case>/`** — the full detail per case: screenshots, the
screen text SU53 and the gateway log returned, failed network calls, and a
manifest tying it all to the user, the app and the time window. This is what
you attach when someone disputes a finding.

Screenshots can be written somewhere other than `Output/` with
`FIORI_SCREENSHOT_DIR` — a network share, typically, so the paths in the report
open for whoever reads it.

## Before your first real run

SU53 and /IWFND/ERROR_LOG are Dynpro transactions whose field labels vary by
release and language, and single sign-on will silently hand you the wrong user.
Both are covered, with the probes that tell you what your system actually does,
in **[docs/adapting-to-your-system.md](docs/adapting-to-your-system.md)**. It is
worth the ten minutes. When something does go wrong,
[docs/troubleshooting.md](docs/troubleshooting.md) is symptom-first.

## Documentation

| | |
| --- | --- |
| [docs/adapting-to-your-system.md](docs/adapting-to-your-system.md) | Probing a new system, the SSO trap, input encodings |
| [docs/large-campaigns.md](docs/large-campaigns.md) | Batches, parallel partitioning, resuming, measured timings |
| [docs/how-it-works.md](docs/how-it-works.md) | How apps are reached and how the diagnostics are driven |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Symptom to cause, and which probe to run |
| [docs/gotchas.md](docs/gotchas.md) | Specific wrong results, and what caused them |
| [docs/development.md](docs/development.md) | Working on the suite; the offline test suite |
| [docs/copilot-studio-agent.md](docs/copilot-studio-agent.md) | Starting a run from a Copilot Studio agent without a password ever passing through the chat |
| [docs/portal.md](docs/portal.md) | A shared web front door: upload a sheet, press Start, download one result sheet, with the shared accounts kept on the server |

## Layout

| | |
| --- | --- |
| [run.py](run.py) | One entry point for every run mode |
| [.github/copilot-instructions.md](.github/copilot-instructions.md), [AGENTS.md](AGENTS.md) | What an AI assistant (Copilot, Claude Code, …) needs to help someone set up and run this safely |
| [conftest.py](conftest.py) | Fixtures: config, credentials, browser contexts, the report writer |
| [tests/test_user_role_authorization.py](tests/test_user_role_authorization.py) | The flow itself, parametrised over the input sheet |
| [fiori/cases.py](fiori/cases.py) | Input sheet loader and validator |
| [fiori/credentials.py](fiori/credentials.py) | Where credentials come from, and what happens when one is missing |
| [fiori/launchpad.py](fiori/launchpad.py) | Finding and opening an app |
| [fiori/about_dialog.py](fiori/about_dialog.py) | Reading the shell's About dialog to confirm which app opened |
| [fiori/su53.py](fiori/su53.py) | Driving SU53 for another user, over a time window |
| [fiori/gateway_log.py](fiori/gateway_log.py) | Driving /IWFND/ERROR_LOG, including its selection screen |
| [fiori/webgui.py](fiori/webgui.py) | Addressing Dynpro fields by their ABAP name rather than by label |
| [fiori/sap_parse.py](fiori/sap_parse.py) | Parsing the ALV grids both transactions return |
| [fiori/result_csv.py](fiori/result_csv.py) | The report: columns, vocabulary, screenshot citation |
| [fiori/evidence.py](fiori/evidence.py) | Evidence bundles and their manifests |
| [scripts/](scripts/) | Setup checks, probes, run modes, report merging, the data scanner |

## Keeping your data out of the repository

Every host here is under `example.net`, and every account is a placeholder like
`TESTUSER`. Those are reserved names that can never resolve, which is what makes
them safe to publish.

```
python scripts/scan_for_internal_data.py                  what would leak
python scripts/scan_for_internal_data.py --install-hook    refuse it at commit time
```

It looks for shapes — URL hosts, UNC paths, SAP application-server instance
names, password-shaped assignments — rather than one organisation's names, so it
works for yours. Run it before your first push.

## Tests

```
python -m pytest tests/ --ignore=tests/test_user_role_authorization.py
```

594 of them, and none need a SAP system: the ALV and Dynpro parsing, the input
loader, the credential resolution, the tile matching and the report format are
all tested against captured screen text and captured tile markup. See
[docs/development.md](docs/development.md).
