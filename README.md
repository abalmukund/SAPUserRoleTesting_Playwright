# SAP Fiori user-role authorization tests (Playwright + Python)

Runs this flow once per row of `Input/UserRole_Input.csv`:

1. Open Fiori and log in as the test user.
2. Navigate to the given tile (or intent hash), recording a wall-clock window.
3. Log out of the test user.
4. Log in as the super user, in a fresh browser context.
5. Open **SU53** and capture authorization diagnostic evidence for the test user,
   validated against the window from step 2.
6. Open **/IWFND/ERROR_LOG** and capture Gateway error-log evidence.
7. Log out of the super user.

Each CSV row declares whether that user is expected to be `allowed` or `denied`,
and the assertions follow from that. Evidence is written either way — a passing
denial is exactly the case you want a screenshot of.

Two outputs, deliberately different in kind:

- **`Output/UserRole_Result.csv`** — one row per case in the agreed column
  layout, with the four `Passed`/`Failed`/`Not Executed` checks and a screenshot
  path for each failure.
- **`evidence/<run>/<case>/`** — the full detail: screenshots, screen text,
  network failures, and a manifest tying them to the user, app, and time window.

## Setup

```bash
pip install -r requirements.txt
python -m playwright install chromium
python scripts/check_setup.py        # verifies this machine before you run anything
```

Every default path is **relative to this project folder**, so the suite runs
from wherever it is cloned.

Then give it something to run:

```bash
cp Input/UserRole_Input.example.csv Input/UserRole_Input.csv   # then edit it
cp .env.example .env                                           # then fill in the passwords
python run.py list                                             # what would run
python run.py sequential -k Test1-                             # one row, to start
```

**`Input/UserRole_Input.csv`** describes *what* to test — the test user, the
launchpad URL, the client, and the app to open. **`.env`** supplies the
credentials and the output paths. The split matters: it is what lets you commit
a sheet, mail it, or paste it into a ticket without it being a secret. See
[The input sheet is not a password file](#the-input-sheet-is-not-a-password-file).

### Ways to run it

| command | what it does |
| --- | --- |
| `python run.py sequential` | one browser, one row at a time, in order |
| `python run.py parallel --workers 8` | one process per group of test users |
| `python run.py batches --size 100` | sequential, in resumable chunks |
| `python run.py list` | what would run, and how it would partition |
| `python run.py check` | verify this machine, open nothing |

Everything after the mode is passed through, so `python run.py sequential -k
Test1- --headed --slowmo 300` works, as does `python run.py parallel --dry-run`.
Each mode is a thin wrapper around `scripts/`, and plain `pytest` still works if
you prefer it — [Running](#running) covers the trade-offs, and
[What parallelism does not fix](#what-parallelism-does-not-fix) covers the one
that matters.

### Nothing in this repository is real

Every host is `example.net` or `example.invalid`, every account is
`TEST_USER_n`, every app-server instance says `example`. Those are reserved
names from RFC 2606 and RFC 6761 that can never resolve, which is what makes
them safe to publish.

`python scripts/scan_for_internal_data.py` enforces it, and
`--install-hook` makes it a pre-commit check so a real hostname, UNC share path
or password cannot be committed by accident. It scans for *shapes* rather than
one organisation's names, so it works for yours too. Run it before your first
push.

### Probe your system first

Do this before the first real run. SU53 and `/IWFND/ERROR_LOG` are Dynpro
transactions whose DOM ids are generated and meaningless, so the helpers find
fields by label — and the labels vary by release. The probe tells you what is
actually there:

```bash
python scripts/probe_webgui.py              # headed, watch it work
python scripts/probe_webgui.py --headless
```

It writes `evidence/probe-<timestamp>/` containing, per transaction, a full
field inventory (`*-fields.json`), the screen text, and a screenshot. It also
reports whether the direct Web GUI URL works at all. If it does not, find the
launchpad tile that opens SAP GUI for HTML and try the fallback path:

```bash
python scripts/probe_webgui.py --tile "Transaction Launcher"
```

If a label in the dump differs from the ones in [fiori/su53.py](fiori/su53.py) —
the "Display for Different User" toolbar text, or the user field in the popup it
opens — add it to the candidate tuple at the top of that file. Nothing else
needs changing. [fiori/gateway_log.py](fiori/gateway_log.py) needs no labels at
all; see below for why.

For SU53 specifically there is a narrower probe that walks the "different user"
path one step at a time, so a failure tells you *which* step broke — the toolbar
click, the popup, or the field inside it:

```bash
python scripts/probe_su53.py --headless
python scripts/probe_su53.py --test-id Test3        # headed, slow-mo
```

It takes the super-user credentials from the input file, so there is nothing to
configure and no password on the command line.

## Input/UserRole_Input.csv

This file says **what** to test. It holds no credentials — see
[below](#the-input-sheet-is-not-a-password-file).

**Input and report are one format** — the same 22 columns in the same order.
You fill in the first twelve; the run fills in the rest.

| column | meaning |
| --- | --- |
| `TestID` | unique per row; keys the result sheet |
| `TestRun` | `Y` runs the row, anything else holds it back |
| `Execution_Date` / `Execution_Time` | left blank; stamped by the run |
| `Test User ID` | the user under test |
| `Business role` | business role being verified |
| `System` | system label; blank uses `FIORI_SYSTEM_LABEL` |
| `Client` | SAP client, e.g. `200`; appended to the URL when it lacks one |
| `URL` | the launchpad URL |
| `Fiori App ID` | Fiori app ID or transaction code, e.g. `F2680`, `KSPI`; **verified against the app that opens** — see [below](#confirming-the-app-that-opened-is-the-app-you-declared) |
| `Fiori App Name` | full app name |
| `SearchAppName` | what to type into the App Finder search; usually a shorter form of the name. **Blank means the app is located by its display name** |
| the ten check and screenshot columns | left blank; written by the run — see [The result sheet](#the-result-sheet) |

The result columns may be left out of a hand-written sheet entirely; the loader
ignores columns it does not recognise, so only the first twelve matter on the way
in. Keeping them means the report and the input are interchangeable: a report can
be pasted back in as an input file, and the two can be opened side by side with
every column lining up.

`Language` and `SAPConnectionName` are still read if you add them — language
otherwise comes from `FIORI_SAP_LANGUAGE` — and so are two more:

| column | meaning |
| --- | --- |
| `Language` | logon language; otherwise `FIORI_SAP_LANGUAGE` |
| `SAPConnectionName` | free text, recorded in the evidence manifest |

Column names are matched through an alias table, so minor header edits
(spacing, capitalisation, `Test User ID` vs `user`) will not break the loader.

### The input sheet is not a password file

The supplied format carried `Test Password`, `SuperUserID` and
`SuperUserPassword` in plain text. Those columns are gone. A matrix of 8,419
rows does not need one account's password repeated 8,419 times, and while it did,
the sheet had to be treated as a secret: gitignored, un-shareable, and
impossible to publish next to the report it produced.

Credentials now resolve **per run**, in this order:

| source | use it for |
| --- | --- |
| the sheet, if it still has the columns | migrating gradually — a value in the sheet still wins |
| `FIORI_SUPER_USER` / `FIORI_SUPER_PASSWORD` | the diagnostic user, which is the same for every row |
| `FIORI_DEFAULT_TEST_PASSWORD` | the password the test users share |
| an interactive prompt, with `FIORI_PROMPT=1` | anything still missing |

Each of those three accepts **alias names**, because the sheet's own vocabulary
is what you reach for when transcribing it into `.env`:

| canonical | also accepted |
| --- | --- |
| `FIORI_SUPER_USER` | `SUPER_USER`, `SUPERUSERID` |
| `FIORI_SUPER_PASSWORD` | `SUPER_USER_PASSWORD`, `SUPER_PASSWORD`, `SUPERUSERPASSWORD` |
| `FIORI_DEFAULT_TEST_PASSWORD` | `TEST_USER_PASSWORD`, `FIORI_TEST_PASSWORD`, `TEST_PASSWORD` |

The prefixed name wins where both are set — `SUPER_USER` alone is generic enough
to collide with something unrelated. A credential that is set but silently *not
read* is the failure worth avoiding here: the run would then report logon
failures that look exactly like real findings. The run header names the variable
that actually supplied each value, so you can see which line was read.

The prompt is the best of the four if someone is at the keyboard: a password
typed into it is not in the sheet, not in `.env`, not in your shell history and
not in a process listing. It is asked **once per run**, before the browser
starts — and parallel or batched runs resolve it once in the parent process and
pass it to their workers, so no worker ever prompts into a log file nobody is
watching.

```bash
FIORI_PROMPT=1 python -m pytest tests/test_user_role_authorization.py -q
```

**Prompting is opt-in, and that is deliberate.** The obvious design is to prompt
"whenever there is a terminal", and that is what this did first — until it was
measured. On Windows `getpass` reads the console directly through `msvcrt`,
ignoring stdin entirely, and under pytest `sys.stdin.isatty()` returns **`True`
even when stdin is redirected from `/dev/null`**. A run with nowhere to read
from blocked on the console, forever, printing nothing — precisely the failure
the terminal check was meant to prevent. An unattended campaign that hangs at
minute zero and reports nothing is worse than one that refuses to start, so the
gate is an explicit flag rather than an inference.

Without the flag, a run missing a credential stops in about six seconds, naming
the users it has no password for.

It fails **before the browser starts**, deliberately. A missing password would
otherwise surface as a failed logon on case 1, which in the report is
indistinguishable from a wrong password or a locked account — a configuration
error dressed up as a finding.

To migrate an existing sheet:

```bash
python scripts/strip_input_credentials.py
```

It never modifies the file you point it at — that file is the only copy of a
matrix somebody has been maintaining by hand, and the passwords in it may be the
only record of what the test users' password actually is. It writes
`<name>_nocreds.csv` alongside, and prints how many *distinct* values it found
in each column (counts, never values), so you can confirm the passwords really
are common before putting one value in `.env`. On the supplied matrix all three
columns held exactly one value across all 8,419 rows.

The run header then reports where each credential came from, sources only:

```
Creds:   super_password=FIORI_SUPER_PASSWORD; super_user=FIORI_SUPER_USER; test_password=FIORI_DEFAULT_TEST_PASSWORD
```

If that line says `input sheet`, the matrix still holds plaintext passwords.

| `expected` | `allowed` (the default) or `denied` — drives the pytest verdict, not the sheet |
| `app_hash` | intent hash, e.g. `#SalesOrder-manage`; takes precedence over searching |

Selected rows are validated before a browser starts, and every problem is
reported at once — a typo in row 40 fails in under a second rather than twenty
minutes into a run. Duplicate TestIDs are rejected, since they would make two
rows indistinguishable in the report.

### Choosing what runs: the TestRun column

`Y` runs the row. Anything else — `N`, or a blank cell — holds it back. The
match is case-insensitive and `Yes`, `true`, `1` and `x` also count as yes.

```
TestID,TestRun,Test User ID,...
Test1,Y,TEST_APP_USER,...      <- runs
Test2,N,TEST_APP_USER,...      <- held back
Test3,,TEST_APP_USER,...       <- held back; blank is the restrictive reading,
                             because holding rows back is the column's purpose
```

Every run prints the selection in its header, so a stray `N` is obvious while
you are still watching:

```
TestRun: 5 of 10 row(s) selected
  running:    Test1, Test2, Test3, Test7, Test9
  held back:  Test4, Test5, Test6, Test8, Test10
```

Two deliberate consequences:

- **A held-back row is absent from the report, not listed as `Not Executed`.**
  That value means a step could not run when it should have — a failed login, a
  transaction that would not open. A row you chose to skip is not a finding, and
  mixing the two would cost the audit column its meaning. The header line above
  is the record of what you skipped.
- **A held-back row is not validated**, so you can park a half-finished row with
  `TestRun=N` instead of it blocking the whole file. Flip it to `Y` and its
  missing fields are reported as usual. Duplicate TestIDs are still rejected
  either way, because a duplicate breaks the report whichever row ran.

An input file with **no `TestRun` column** is the older format: every row in it
runs. Absent is not the same as blank.

## Running

```bash
python -m pytest tests/test_user_role_authorization.py        # the whole matrix
python -m pytest -k "Test1-"                                  # one row
python -m pytest tests/test_user_role_authorization.py --headed --slowmo 300
python -m pytest -k "sap_parse or cases or result_csv or ui5"  # offline, no system
```

A row takes about **65 seconds** on this system: two logins, an App Finder
search, and two Dynpro transactions. So budget roughly a minute per row for the
matrix, and use `-k` while you are still shaking out selectors.

Measured breakdown of one case, which is worth knowing before trying to
optimise anything:

| phase | seconds |
| --- | --- |
| log in as test user | 7 |
| open the app | 8 |
| screenshots, HTML, network JSON, About dialog | 7 |
| **log out of test user** | **21** |
| log in as super user | 7 |
| open and read SU53 | 4 |
| open and read `/IWFND/ERROR_LOG` | 3 |
| log off super user | 10 |
| total | 67 |

The two sign-outs are 31 of those 67 seconds — more than every piece of actual
testing combined. The diagnostics people assume are slow are 7 seconds, because
both grids are read as text and filtered in Python rather than driven through
Dynpro dialogs.

### Running a large campaign in batches

At a minute a row, a few thousand rows is days of wall clock. Holding that in
one pytest process is a bad bet: a hang, a reboot or a dropped VPN takes the
whole run, and there is no way to retry part of it.

```bash
python scripts/run_batches.py --size 100 --dry-run     # plan it first
python scripts/run_batches.py --size 100 --timeout 9000
python scripts/run_batches.py --size 100 --from 12 --to 20   # resume, or re-run
```

Each batch is **its own pytest process**, with its own timestamped report and
evidence folder, so:

* a batch that crashes or is killed costs one batch, not the campaign
* `--timeout` puts a hard ceiling on a batch, so a wedged browser cannot stall
  the queue — the batch is killed and the next one starts
* every completed row is already on disk, because the report is flushed per case
* the input file is loaded and validated **once, up front**, so a bad row fails
  in under a second instead of being discovered in batch 40

Underneath it is just two settings, `FIORI_BATCH_SIZE` and `FIORI_BATCH`, which
slice the rows TestRun already selected. The two controls compose: TestRun says
which rows are in the campaign at all, the batch says how much of it this
process runs. An out-of-range batch number is an **error**, not an empty run —
driving 85 batches from a script, a batch that quietly tests nothing and reports
success is the failure you would never notice.

Batches run **sequentially, never in parallel**, and that is deliberate. Two
browsers as two different SAP users would be fine; two as the *same* user is
not, because SAP sessions are sticky and the suite's whole guarantee is that a
case's evidence belongs to the user it names. Parallelising needs the matrix
partitioned by test user first.

Plan for the evidence, too: about **6 MB and 12 files per case**.

### Running in parallel, partitioned by test user

```bash
python scripts/run_parallel.py --workers 4 --dry-run   # see the partition
python scripts/run_parallel.py --workers 4
python scripts/combine_reports.py --run-id <run-id>    # merge the parts
```

**Why the partition is by user and not by row count.** A test user's SU53 data
is their own, so workers holding different users cannot read each other's
evidence. Two workers holding the *same* user would overlap each other's
measured windows and attribute one row's denials to another — which is the one
way this suite can produce confident, wrong findings. So every row for a user
stays in one process, in file order.

Users are packed heaviest-first, because the distribution is very uneven: on
the supplied matrix the busiest user has 737 rows and the lightest 74, and
round-robin would leave one worker running for hours after the others finished.

| workers | wall clock | note |
| --- | --- | --- |
| 1 | 152 h | |
| 4 | 38 h | |
| 8 | 19.5 h | |
| 12 | 13.3 h | floor — one user has 737 rows |

**A user is never split, so no number of workers beats the heaviest user.** Past
12 workers you are adding load for nothing.

This was only built after measuring that it is safe —
`scripts/probe_parallel.py` confirmed on this system that two concurrent Web GUI
sessions as the **same super user** coexist (no multiple-logon dialog, neither
kills the other) and that each session's SU53 keeps its own target user after
both have been filtered. That matters because there is only **one** diagnostic
user for the whole campaign — it comes from `FIORI_SUPER_USER`, and the supplied
matrix named the same account on all 8,419 rows before that moved to `.env` — so
partitioning by test user does *not* separate the diagnostic sessions.
**Re-run that probe before trusting this on another
system** — a system with `login/disable_multi_gui_login` set would raise a
dialog whose options include terminating the other session.

Each worker gets its own report, because four processes appending to one CSV
would interleave half-written rows. They share one `FIORI_RUN_ID`, so all the
evidence lands in one folder and the parts can be matched up;
`combine_reports.py` merges them in TestID order and checks for duplicate
TestIDs (which would mean the partition leaked) and for missing rows.

#### What parallelism does not fix

The Gateway error log is **system-wide** and read without scrolling — 13 visible
rows on this system, already carrying nine other users' errors. More workers
means a higher arrival rate and a shorter visible history, so an entry can
scroll off before it is read.

The suite detects this rather than guessing: if the oldest row on the page is
newer than the window opened, the page cannot prove an absence, and
`Fiori_gateway_errorlog` reports `Not Executed` instead of a `Passed` it has not
earned. See `gateway_page_covers_window` in [fiori/sap_parse.py](fiori/sap_parse.py).
Expect more of those as the worker count rises — that is the guard working.

Finding entries is unaffected: they prove themselves whatever the page covered.
Only an absence needs the coverage check.

### The input file does not have to be UTF-8

It is maintained in Excel, which writes `cp1252` on a Windows machine, so both
are accepted — `utf-8-sig` first, `cp1252` as the fallback, and the run header
says which one was used.

This is not hypothetical tidiness. A real 8,419-row file would not load at all:
it died on byte `0x96`, the en-dash in `Customer – 360° View`, with a
`UnicodeDecodeError` that named a byte offset and nothing else — no row, no
column, no hint that the encoding was the problem. There were 84 such bytes,
en-dashes and non-breaking spaces and degree signs in real SAP app names.

## The result sheet

In the exact column layout of `Output/UserRole_Result.sample.csv`. That sample is
the contract: [tests/test_result_csv.py](tests/test_result_csv.py) asserts our
header matches it byte for byte, so column drift fails a test instead of
silently breaking whatever reads the sheet.

**Each execution writes its own file**, stamped with the run time, so no run can
overwrite an earlier one's results:

```
Output/UserRole_Result_20261208-091500.csv
Output/UserRole_Result_20261208-104500.csv
```

The stamp is the **run id**, which is also the name of the evidence folder — so
a report and the evidence behind it carry the same one and can still be matched
up months later:

```
Output/UserRole_Result_20261208-091500.csv   <-> evidence/20261208-091500/
```

`TestID` in the sheet is the TestID from the input file, not a running count, so
it means the same thing across every report.

#### Input and report are one format

The report is the input sheet's 22 columns, in the same order. Not a superset —
the same list, asserted by
[tests/test_result_csv.py](tests/test_result_csv.py) against the example input,
so the two cannot drift apart.

That is only possible because the input carries no credentials. While it did,
there was always one column the report had to withhold, and the two formats
could never line up.

Two things it buys.

**A failure that is really an input defect is readable in one file.**
`SearchAppName` is the column that earns this. Apps are located by name, so when
a row fails with "app not found" that column is the string that was actually
searched for. On the supplied matrix it is **blank on every row**, which is
itself the explanation for a whole class of failures — and it is reported blank
rather than defaulted to the app name, because the blank is the finding.

**A report filtered down to its failures re-runs them.** Delete the passed rows,
point `FIORI_INPUT_FILE` at what is left, and run. The loader ignores the result
columns on the way in, and the report writes `TestRun=Y` on every row it reports,
so the filtering *is* the selection.

`TestRun` is written as `Y` rather than copied from the input row, deliberately:
a reported row is by definition one that ran, and a sheet with no `TestRun`
column parses as empty — which on the way back in means *hold this row back*.
Echoing it would produce a report that selects nothing when fed back.

That path exists for a specific failure: the ~5% of rows whose SU53 filter
misses. Those are reported `Not Executed` and have to be re-run **within hours**,
because SU53's own data ages out — which makes going back to an 8,419-row sheet
and matching TestIDs by hand not a realistic recovery.

Since the report holds no credentials either, it can be handed to someone else
and re-run by them without their ever having held a password.

Set `FIORI_RESULT_TIMESTAMP=false` for a single fixed filename instead, which is
what a downstream job watching one path wants. In that mode the file is replaced
at the start of each run, or appended to if `FIORI_RESULT_APPEND=true`.

Screenshots carry their own timestamps already, so they never collide between
runs either.

### What Passed and Failed mean here

The five check columns are **observations, read literally**:

| column | `Passed` means |
| --- | --- |
| `Login_Check` | the test user got into the launchpad |
| `Fiori_App_execution` | the row's declared app opened and ran with no rejected OData calls |
| `Fiori_App_ID_executed` | the app that opened is the one `Fiori App ID` names — see [below](#confirming-the-app-that-opened-is-the-app-you-declared) |
| `Fiori_gateway_errorlog` | no Gateway error-log entries in the measured window |
| `Authorisation check` | SU53 recorded no *significant* failed check in the window — see the shell-noise ignore list below |

They are **not** a verdict against the `expected` column. For a row you declared
`denied`, `Failed` here is the evidence you went looking for, and the *pytest*
result — not this sheet — tells you whether that matched expectations.

This split is deliberate. A column called "Authorisation check" reading `Passed`
because a denial happened to be expected would be read wrong by anyone auditing
the report later. The sheet stays factual; the expectation lives in the
input file and in each case's `manifest.json`.

`Not Executed` means the step genuinely did not run:

- login failed, so nothing downstream was attempted (as in row 1 of the sample),
- the diagnostic transaction never opened, usually because the *super* user is
  not authorized to run it — the step did not happen, so there is nothing to
  report either way, or
- a filter could not be applied, so the screen's contents cannot be attributed
  to this user — an unfiltered Gateway log lists everyone's errors, and
  reporting either a hit or a miss from it would be a lie.

The run log names which of these happened, because they need different people:
the second is a user-setup problem, the third a selector problem in this suite.

### Screenshots

Captured only for failures, named to the sample's convention with the TestID and
a timestamp added for uniqueness:

```
LoginErrorScreenshot_Test1_20261207-152042.png
FioriAppScreenshot_Test3_20261207-152042.png
AuthErrorScreenshot_Test3_20261207-152042.png
GatewayErrorScreenshot_Test4_20261207-152042.png
```

**`FIORI_SCREENSHOT_DIR` is where they are written.** Point it at a share and
they are published straight onto it, so the paths in the sheet open for whoever
reads it:

```
FIORI_SCREENSHOT_DIR=\\SERVER.example.net\Share\UserRoleAutomation\Output
```

Backslashes are literal in `.env` — do not double them. Blank writes the PNGs
next to the result file, which is the default.

If the directory cannot be written, the suite **fails over to the local folder
at the start of the run** and cites that instead, printing a warning. The check
is a real write-and-delete probe, done up front rather than on the first failed
copy: a share that is unreachable when the run begins will be unreachable
throughout, and a sheet citing a path that holds no file is worse than one
citing a local path.

**`FIORI_SCREENSHOT_BASE` is a separate thing** — what the sheet should *say*,
when that differs from where the files went. Use it only when the share is
mounted under another name on the reader's machine; leave it blank when
`FIORI_SCREENSHOT_DIR` is already the shared location, and the sheet will cite
the real path.

The result sheet itself stays at `FIORI_RESULT_FILE` either way; only the
screenshots move. And the per-case evidence bundle is always written locally —
see below.

## Evidence

One self-contained folder per case:

```
evidence/<run-id>/<user>-<app>/
    manifest.json          everything machine-readable
    01-launchpad.png       what the test user saw
    02-after-open.png      and what happened when they opened the app
    03-su53.png / .txt     the authorization diagnostic
    04-gateway-log.png / .txt
    network-failures.json  4xx/5xx responses, with the OData URLs
```

`manifest.json` is the artifact to attach to a ticket. It names the user, the
app, the measured time window, the outcome, and the exact SU53 rows that
reported a denial — each with its own timestamp, object and verdict text — so
the screenshots are not floating free of their context.

The SU53 and Gateway blocks each record what was actually reachable, which is
what you check first when a column reads `Not Executed`:

| field | meaning |
| --- | --- |
| `transaction_opened` | the transaction ran at all (false ⇒ a *diagnostic* user authorization problem) |
| `user_filter_applied` | SU53 was scoped to the test user, confirmed by the screen title |
| `rows_read` | rows parsed out of the ALV |
| `failing_rows_in_window` | every denial in the window, shell noise included |
| `significant_failing_rows` | those that decide the verdict |
| `ignored_objects_in_window` | the shell-noise objects that were set aside |
| `users_seen` | (Gateway) every user in the log, showing the attribution was real |

## The SSO trap — read this one

Against the live system, the first run looked like a clean pass: login
"succeeded", the shell rendered, evidence was collected. The header gave it
away — it read **"Profile of &lt;the name of whoever was logged into Windows&gt;"**,
not the test user. The launchpad URL had authenticated the *machine's Windows
account* through SSO, `perform_login` saw a shell already on screen and returned
without ever submitting the test user's credentials, and every number collected
described the wrong user's authorizations.

In the tables below, `WINUSER` stands for that Windows account — on your machine
it will be your own ID, which is exactly what makes this easy to miss.

Two things now prevent that:

**1. The session is primed with Basic auth before any navigation.** Order is
everything, and this was settled by experiment:

| what we did | who the server said we were |
| --- | --- |
| navigate to the launchpad, then check | `WINUSER` ❌ |
| prime with Basic auth, then navigate, then check | `TEST_APP_USER` ✅ |
| `--auth-schemes=basic,digest`, then navigate | `WINUSER` ❌ |

A browser *navigation* gets an SSO challenge that Chromium answers with the
Windows account, minting a session cookie for the wrong user that everything
afterwards rides on. An *API request* issued first makes the context's
`http_credentials` answer a Basic challenge instead, minting the cookie for the
intended user — and the later navigation just reuses it. Restricting Chromium's
auth schemes does **not** work; don't reach for it instead.

### Incognito does not replace this

Chromium is launched with `--incognito`, but be clear about what that buys.
Every Playwright `new_context()` is *already* incognito-equivalent — its own
cookie jar, no on-disk profile, nothing shared with a previous context — so the
per-user isolation this suite relies on was always in place. And `--incognito`
does **not** stop Windows integrated authentication: Kerberos and NTLM answer
with the OS account regardless. Measured on the live system:

| | who the server said we were |
| --- | --- |
| incognito, no credentials, no priming | `WINUSER` ❌ |
| incognito + credentials, no priming | `WINUSER` ❌ |
| incognito + credentials + priming | `TEST_APP_USER` ✅ |
| no incognito + credentials + priming | `TEST_APP_USER` ✅ |

So the flag is harmless defence-in-depth, but priming is what actually pins the
session to the intended user. Don't remove it on the assumption incognito has
it covered.

**2. Identity is verified against the server, not inferred.** After logging in,
[fiori/whoami.py](fiori/whoami.py) calls `/sap/bc/ui2/start_up` — the
launchpad's own bootstrap service, which needs no special authorization — and
compares the `id` it returns with the intended user. A mismatch fails the test
immediately with both names. A role test that silently runs as somebody else is
worse than one that fails.

The verified user and their role are recorded in every `manifest.json`.

## How apps are reached on this system

The probe found this launchpad has **no tiles on the home page** (the spaces
menu returns "No data") and **no shell search box**. So neither tile-clicking
nor the search intent can work, and the suite uses the **App Finder**
(`#Shell-appfinder`) instead — which is the better tool for role testing
anyway, since it lists exactly the apps the user is authorized for.

Two traps found there, both now handled:

- App Finder tiles are `sapUshellAppBox`, **not** `sapMGT`. Matching only
  `sapMGT` makes a full catalog read as zero apps.
- The App Finder shows **"No apps to display" while it is still searching**.
  Reading the result before UI5 goes idle reports every app as missing. Its
  spinner is `sap.m.BusyIndicator` (`.sapMBusyIndicator`), a different control
  from the two busy indicators [fiori/ui5.py](fiori/ui5.py) already watched.
- Its **container reports zero size even when the App Finder is working**, so
  waiting for that container to be *visible* times out on a usable page — which
  is exactly how a working App Finder got reported as "unavailable" for 64
  seconds. Readiness is judged on the container being *attached* and the search
  box being visible.

And one on the diagnostic side: `perform_login` requires either a Fiori shell
or a logon form, and a Dynpro screen is **neither**. With Basic-auth priming no
form is shown, so it declared a perfectly good SU53 session a login failure.
The Web GUI now uses `login_if_form_present`, which submits a form only if one
is actually on screen and otherwise lets `wait_for_screen` judge whether the
transaction rendered.

If your system differs, run the probe rather than guessing:

```bash
python scripts/probe_launchpad.py            # headed, watch it
python scripts/probe_launchpad.py --test-id Test3
```

It reports what the header contains, whether a search box exists, what the home
page renders, what the spaces menu offers, and whether the App Finder finds the
app — then names the navigation strategy that should work.

## How the diagnostics are actually driven

Both transactions turned out to work differently from how you would design them,
and each cost a run's worth of `Not Executed` columns before being pinned down.
If you read only one part of this file, read this one: every subsection below is
a way the suite reported something confident and wrong.

### SU53 has no user field — you have to ask for a different user

On this release SU53 has **no user field on its initial screen**. It opens
straight onto the current user's own checks, titled "Display Authorization Data
for User \<whoever ran it>". So there is nothing to fill in.

The way in is an application-toolbar entry, **"Display for Different User"**,
rendered as a plain `<span>` — its tooltip says something else entirely ("Stored
Checks for Other Users (Shift+F5)"), so it is matched by visible text with the
tooltip as a fallback. Clicking it opens a **"Select User"** popup whose input
carries the tooltip "User Name in User Master Record" and the label "Users".

Success is confirmed by the **screen title naming the target user**, not by the
clicks having happened. Without that check a filter that silently failed would
report the *super* user's own authorization failures as the test user's — a
false result that looks entirely plausible in the sheet. It earned its keep
immediately: it caught exactly that and reported `Not Executed` instead.

**It was a race, not a selector.** Two runs reported "could not find a user
field on the SU53 screen" while the identical path worked by hand and in
`scripts/probe_su53.py`. The only difference was that the probe spent a few
seconds dumping the screen before clicking. SU53's application toolbar paints a
beat *after* the Dynpro body that `wait_for_screen()` waits on, and both the
toolbar lookup and the field lookup used `count()`/`is_visible()` — which are
instantaneous reads, not waits. So on a screen that had not finished painting,
every candidate missed and the code concluded the field did not exist.

`fill_field` now takes an optional `timeout` that retries the whole strategy
list until a deadline, and the toolbar entry is waited for properly. If you add
a lookup for something that has just been opened, wait for it; do not probe it.

**Waiting properly was not quite enough.** Across 43 live cases the filter still
missed twice — about **5%**, always on timing, always under load. So the filter
is now *retried*, `FIORI_SU53_FILTER_ATTEMPTS` times (default 3):

* the **whole sequence** is retried, not just the field fill, and each attempt
  reopens SU53 first. A half-opened "Select User" popup leaves the screen in a
  state the next fill cannot reason about, so an attempt that starts clean is
  the only kind worth making;
* **later attempts wait longer** (`1.0, 1.75, 2.5 ×`). A first attempt that lost
  a race deserves more patience, not the same budget again;
* `_apply_user_filter` returns its *reason* rather than writing a warning, so a
  retried success reads as a success instead of three failures and a success.
  `filter_attempts` in the manifest records how many it took — `>1` means a race
  was lost and recovered.

This is worth retrying rather than accepting because the loss is permanent. An
unfiltered SU53 is reported `Not Executed`, so at 5% an 8,419-row campaign loses
the authorization evidence for roughly **420 rows** — and SU53's own data ages
out within hours, so re-running the row is the only recovery. Catching it inside
the run costs a few seconds; catching it afterwards is not possible.

### SU53 is a grid, so it is read row by row

This release's SU53 is an ALV listing *every* recorded check — 26 rows in a
typical capture — each with its own Date, Date/Time, Type, Application Name,
"Result of Authorization Check" and Object. Rows are parsed individually
([`parse_su53_rows`](fiori/sap_parse.py)), anchored on the date/time cell. Note
the time carries milliseconds as a fourth colon-separated group
(`16:18:48:883`).

Per-row parsing is not tidiness. The whole-screen test — "a failure phrase
appears somewhere" *and* "a timestamp falls in the window" — can be satisfied by
two **different** rows, so an old failure sitting above an unrelated recent row
reads as a failure inside the window.

Two more traps in the same rows:

- **The object column is read only from the cells after the verdict.** The
  "Application Name" column sits *before* it and holds a transaction code —
  which for a namespaced transaction like `/IWFND/ERROR_LOG` is
  indistinguishable from a namespaced authorization object. Scanning the whole
  row names the transaction as the thing that was denied.
- **Namespaced objects needed adding to the matcher.** A live run reported a
  real denial as `objects denied in-window: []` because the object was
  `/UIF/FLEX`, which the `S_TCODE`-shaped pattern did not match. A report that
  names no object is nearly useless to whoever has to fix the role. The first
  object after the verdict is the one checked; any that follow are its field
  names.

A related trap in the same screen: this release words its verdict
**"Authorization check not successful"** and **"No authorization in user master
record"**, neither of which contains the word *failed*. A screen listing 26
failures was classified as reporting none at all until those phrases were added.
If you meet another wording, add it to `_FAILURE_PHRASES` and give it a test.

### /IWFND/ERROR_LOG has no selection screen at all

It opens directly onto an ALV grid with Date, Time and User as columns and no
input fields anywhere. An earlier version tried to fill in user and date filters
and found nothing to fill, which is why the Gateway column also read
`Not Executed`.

So the grid is **read and filtered in Python** instead
([`parse_gateway_rows`](fiori/sap_parse.py)). Rows arrive preceded by an
accessibility hint, with cells separated by tabs and newlines:

```
To select a row, press the space bar.
    145 <tab> 1 <tab> 07.12.2026 <tab> 16:13:36 <tab> CPDS4DCPI01
```

The parser anchors on the **date cell**, not on column positions, because ALV
columns can be reordered or hidden and a positional parse would then read the
wrong field.

Both filters matter, and for different reasons:

- **the user filter**, because the log is shared — another user's errors would
  otherwise be reported against this test (that `CPDS4DCPI01` row above is real,
  and it sat nine minutes from a `TEST_APP_USER` row);
- **the window**, because the log is long-lived — every previous run's errors
  would otherwise be counted again, failing every user after the first.

The grid counts as readable if its own column headers are on screen even when it
holds no rows: **an empty log is a real result**, not a failure to read one.

### A refused transaction looked exactly like a clean result

The worst of the three, because it produced a confident `Passed` from nothing.

The Web GUI start page — the "SAP GUI for HTML / SAP NetWeaver 758" splash —
renders the same `.urBdyStd` body as a real Dynpro screen. So `wait_for_screen`
could not tell them apart, `open_transaction` returned success for a transaction
that never opened, and the empty screen parsed as "no Gateway errors for this
user" — a `Passed` resting on no evidence at all.

A caution about diagnosing this, learned the hard way: when the Gateway log
first came back empty, the diagnostic user's own SU53 showed `S_TABU_NAM` on
`/IWFND/SU_ERRLOG`, `S_TABU_DIS` and `S_GUI` denied at exactly the right second,
which looked like a conclusive explanation. It was not — those checks fail
harmlessly and the transaction reads 13 rows perfectly well. The real cause was
reading the screen before it had finished loading. **A plausible SU53 denial
timed to your failure is not proof it caused it.**

`open_transaction` and `switch_transaction` now call `verify_transaction`, which
reads the GUI's own system-information footer:

```
System   S4D (200)      Client  200
User     TEST_DIAG    Screen  SAPLSLVC_FULLSCREEN/0500
Transaction  SU53
```

It is deliberately **asymmetric**: a contradiction raises, an unreadable
indicator does not. Being strict would fail runs on releases with no such
footer; being silent is what caused the bug.

And it **polls** rather than reading once. The splash is genuinely on screen
*while a transaction loads*, so the first version of this check sampled
immediately, saw the splash, and reported a perfectly healthy SU53 as "did not
open" — the same read-too-early mistake as the toolbar click above, committed
while fixing it. Three bugs in this file had one shape: a one-shot read of a
screen that was still painting.

Two parsing traps live in that one small block, both now covered by tests:

- SU53's ALV has a **"Type" column whose value is literally "Transaction"**,
  followed by the application name — so searching for the bare word matched a
  *data row* and concluded SU53 was showing `/IWFND/ERROR_LOG`. The pattern
  anchors on the preceding `Screen <program>/<dynpro>` instead.
- The theme separates each label from its value with a **non-breaking space**
  (U+00A0), so a `[ \t]` separator matched "Transaction" and then stopped dead.

When a transaction does not open, the column is `Not Executed` **with the reason
attached**, and the reason distinguishes the two cases that need different
people: "the transaction never opened" is the diagnostic user's authorizations,
a setup problem; "it opened but could not be filtered" is a selector problem in
this suite.

## More things that will bite you

### SU53 has no time-range selection

It shows the *most recent* failed authorization checks for a user. So the time
scoping is done from this side: the suite records wall-clock around step 2 and
asserts the timestamp SU53 reports falls inside that window.

If you need genuine server-side time filtering, `STAUTHTRACE` is the transaction
that has it. It needs the trace switched on and is heavier, which is why it is
not the default here.

### SU53 timestamps are on the SAP system clock

Not this machine's clock. If they differ and you do not say so, every `denied`
case fails with "no failed check inside the window" while the screenshots
plainly show the failure.

Set `FIORI_SYSTEM_TZ_OFFSET_MINUTES` to (system time − local time) in minutes.
To find it on the first run:

```bash
# record the timestamps without failing on them
FIORI_ASSERT_SU53_TIMESTAMP=false python -m pytest tests/test_user_role_authorization.py
```

Then compare `su53.timestamps` against `time_window` in any `manifest.json`.
Transaction `STZAC` shows the system time zone directly.

### The time window must not reach into the previous row

Found by running the full matrix, and invisible in a single-row run.

`FIORI_SU53_TOLERANCE_MINUTES` pads the measured window to absorb clock skew. At
its default of 10 minutes that pad reaches back **further than a row takes to
run** (about 65 seconds), so in a 10-row matrix every row's window covered the
entire run and each row inherited every earlier row's denials.

The giveaway was the shape of the numbers — failures per row went 8, 10, 12, 14,
16, 18, 19, 20, 20, 20. Monotonically rising counts are not what a real set of
findings looks like; they are an accumulator.

`TimeWindow` now takes a `not_before` floor — the moment that case's own session
was opened — and the backward pad is clamped to it. A case's authorization
checks cannot predate its own logon. The forward pad needs no clamp, because
SU53 is read before the next case starts.

Both the floor and the window actually checked are recorded in
`manifest.json`, and [tests/test_time_window.py](tests/test_time_window.py)
pins the clamp down — including that the floor is shifted into system time
along with the window, which if missed clamps against the wrong instant and
looks perfectly plausible while doing it.

### Some authorization checks fail for everybody

The Fiori shell checks a few authorization objects on **every** navigation,
whoever the user is and whatever the app. A correctly-authorized user who opened
their app perfectly well still logs them, so counting them makes every row fail.

The one observed on this system is **`/UIF/FLEX`** — the UI-adaptation ("Adapt
UI") check the launchpad runs on each navigation, with fields `/UIF/KEYU` and
`/UIF/CHTY`. An ordinary business user is not meant to have it. It appeared four
times inside a two-minute window for a user whose app loaded cleanly with no
rejected OData calls, and it turned the `Authorisation check` column to `Failed`
— which would mislead anyone auditing the report.

So `FIORI_SU53_IGNORE_OBJECTS` lists objects that are **recorded but do not
decide the verdict**. They stay in `failing_rows_in_window` in the manifest and
the run log names them; they are simply excluded from
`significant_failing_rows`, which is what the pass/fail test reads.

```bash
FIORI_SU53_IGNORE_OBJECTS=                       # count everything
FIORI_SU53_IGNORE_OBJECTS=/UIF/FLEX,S_ESH_CONN   # add Enterprise Search too
```

The default holds exactly one object, and only because it was observed. **Add to
it deliberately, not to quieten a failure you have not explained** — anything
listed here can no longer fail a test.

### Confirming the app that opened is the app you declared

Apps are located by **name** — `SearchAppName`, or `Fiori App Name` — because
that is what the input file supplies and what the App Finder searches on. The
file also declares a `Fiori App ID`, and for a long time nothing connected the
two: the ID was carried into the report column, the evidence folder name and an
assertion message, and never checked against anything.

That left a silent failure mode. If a name resolved to a *different* app than
the ID denotes — a renamed app, two apps with similar names, an ambiguous search
hit — the suite would test whatever it found and report it under an App ID
nobody had verified. The resolved intent hash is no help here; none of them
carries the ID:

| declared | searched for | intent that opened |
| --- | --- | --- |
| `F3697` | Manage Direct Activity Allocation | `#ActivityAllocation-manageActivityAllocation` |
| `KSPI` | Run Plan Price Calculation | `#CostCenter-excutePlanPriceforCCtrs?sap-ui-tech-hint=GUI` |

The shell answers the question itself. **User menu → About** opens a dialog
naming the running app, and the two app types put the ID in *different* fields:

| About field | native Fiori (F3697) | classic transaction (KSPI) |
| --- | --- | --- |
| `Title` | Manage Direct Activity Allocation | Run Plan Price Calculation - Cost Centers |
| `ID` | `F3697` | *not shown* |
| `Technical Component ID` | `fin.co.directactivityallocation.manage` | `KSPI` |
| `Framework ID` | `UI5` | `GUI` |

So `ID` carries the Fiori app ID and `Technical Component ID` carries the
transaction code — which is exactly the pair of forms this input file's column
holds. Both are read, and a declared ID matching *either* confirms the app;
checking only the first would reject every correctly-declared row of one kind.

A second, independent reading is taken from the UI5 `AppLifeCycle` service
(`sap.app.id` on the running component). It covers only native Fiori apps —
classic transactions report `applicationType: "TR"` with no component and no
manifest — which is why the dialog, not the API, is the primary source. Where
both exist and **disagree**, neither is trusted and the case is reported as
unverified rather than asserted on.

```bash
FIORI_READ_ABOUT=false      # skip the check entirely (saves one dialog per case)
FIORI_ASSERT_APP_ID=true    # make a mismatch fail the row, not just notify
```

The result sheet carries the outcome in its own column pair,
**`Fiori_App_ID_executed`** and **`Fiori_App_ID_error SS`**, using the full
vocabulary:

| value | meaning |
| --- | --- |
| `Passed` | About names the declared app |
| `Failed` | About names a *different* app — this row tested the wrong one |
| `Not Executed` | the check could not run: nothing opened, no `Fiori App ID` declared, the dialog could not be read, or `FIORI_READ_ABOUT=false` |

That third value is why the column is worth having. "Could not verify" and
"verified as wrong" need different people to act, and without a column of its
own they were indistinguishable in the sheet.

#### A mismatch notifies; it does not fail the row

By default (`FIORI_ASSERT_APP_ID=false`) a mismatch is reported three ways and
goes no further:

* `Failed` in `Fiori_App_ID_executed`, citing `Fiori_App_ID_error SS` — the
  About dialog itself, which names the app that really opened;
* an **`AppIdMismatch` warning in pytest's warnings summary**, naming the
  declared ID, the observed ID, what was searched for and the intent that
  opened;
* a note in the evidence manifest.

What it does *not* do is fail the case or touch `Fiori_App_execution`. The row
keeps whatever verdict its authorization evidence earned.

That is a measured choice rather than a cautious one. An App ID mismatch is a
defect in the **input row**, not in the user's authorizations: this matrix
leaves `SearchAppName` blank on all 8,419 rows and has **135 app names that are
a prefix of another app's name**, so failing on a mismatch would bury the
authorization findings the campaign exists to produce under input-data defects.

Set `FIORI_ASSERT_APP_ID=true` once the App ID column is trustworthy. A mismatch
then also sets `Fiori_App_execution` to `Failed` — that column means the row's
*declared* app opened and ran cleanly, so a row which exercised a different app
has not satisfied it — and fails the pytest case *before* the authorization
assertions, so "you tested the wrong app" is the message the reader sees first.

Note which of those follows the switch and which does not:
`Fiori_App_ID_executed` always reports what About saw, because the sheet has to
distinguish "wrong app" from "could not check" whatever the verdict policy is.
Only `Fiori_App_execution` and the pass/fail follow `FIORI_ASSERT_APP_ID`.
Collapsing the two is a real bug and was one: the live test first read the App ID
column to decide `Fiori_App_execution`, which failed that column on a
notify-only run — the one column the default exists to leave alone. The decision
now lives in `app_execution_verdict()` in
[fiori/result_csv.py](fiori/result_csv.py), pinned offline.

Sheet and verdict both read `identity_state()`, so they cannot disagree about
*what was observed*.

Three things are deliberately `Not Executed` rather than `Failed`: an app that
never opened (there is nothing to identify, and the open outcome is asserted
separately), a row with no `Fiori App ID` (nothing to check against — the
observed ID is still recorded in the manifest, which is the cheapest way to fill
the column in), and a dialog that could not be read.

That last one matters most: marking an unreadable dialog `Failed` would send
someone hunting for a role problem that does not exist, when the app may well
have been the right one.

The dialog is opened **after the SU53 window has closed**. It is a navigation
inside the shell, so anything it checks would otherwise land inside the window
and be reported as an authorization finding against the app under test.

Evidence per case: `02b-about.png` and an `about` block in `manifest.json`
holding every field, both readings, and the raw text.
[tests/test_about_dialog.py](tests/test_about_dialog.py) pins the parsing down
offline against verbatim captures of both dialog shapes, and
`scripts/probe_about.py` dumps the dialog for one row if a new release moves
things around.

### A missing tile produces no SU53 entry, and that is correct

Authorization can be denied at three different layers, and they leave different
evidence:

| outcome | what happened | SU53 entry? |
| --- | --- | --- |
| `tile_missing` | no catalog/group assignment, so the tile never renders | **No** — the app never started, so no check ran |
| `opened_with_error` | app launched, then reported an authorization error | Yes |
| `nav_failed` | navigation never completed | Usually |
| `opened` | app rendered cleanly | No |

The suite encodes this: for a `tile_missing` denial it confirms the denial at
the launchpad layer and does *not* assert on SU53. Asserting there would fail
every correctly-unassigned user.

## Why each user gets a fresh browser context

SAP sessions are sticky. Signing out of Fiori ends the ABAP session, but cookies
on the ICF path, SAML artifacts, and any `MYSAPSSO2` ticket can survive in ways
that log you straight back in as the previous user. A test that thinks it is the
super user while still carrying the test user's session produces evidence that
looks fine and means nothing.

So [fiori/sessions.py](fiori/sessions.py) builds a new context per user and
never loads `storage_state` — that file holds one captured user, and loading it
would pin every case to that user regardless of what the CSV says, the kind of
bug that makes a whole role matrix pass. The explicit logout in step 3 still
runs, because it is part of the flow under test; the fresh context is
belt-and-braces on top of it.

**SSO caveat:** if your system logs on through an IdP, logging in as a specific
*named* test user may be impossible — the IdP will silently re-authenticate
whoever the browser already is. Role testing generally needs form-based logon
against the SAP logon page. If `perform_login` cannot reach a logon form, that
is what it is telling you.

## Layout

| Path | What it does |
| --- | --- |
| [fiori/ui5.py](fiori/ui5.py) | Waits for the SAPUI5 runtime to go idle. See below. |
| [fiori/launchpad.py](fiori/launchpad.py) | Tiles, intent navigation, logout, and the access-attempt probe |
| [fiori/webgui.py](fiori/webgui.py) | SAP GUI for HTML driver: OK codes, label-based fields, field inventory |
| [fiori/su53.py](fiori/su53.py) | SU53 capture and parsing |
| [fiori/gateway_log.py](fiori/gateway_log.py) | /IWFND/ERROR_LOG capture |
| [fiori/sap_parse.py](fiori/sap_parse.py) | Dynpro text parsing — timestamps, auth objects, denial phrases |
| [fiori/sessions.py](fiori/sessions.py) | One browser context per SAP user |
| [fiori/evidence.py](fiori/evidence.py) | Evidence bundles, network recording, time windows |
| [fiori/cases.py](fiori/cases.py) | UserRole_Input.csv loader and validator |
| [fiori/credentials.py](fiori/credentials.py) | Where passwords come from, now that the input sheet holds none |
| [fiori/about_dialog.py](fiori/about_dialog.py) | Reads the shell's About dialog to confirm which app opened |
| [fiori/result_csv.py](fiori/result_csv.py) | UserRole_Result.csv writer and screenshot citation |
| [fiori/login.py](fiori/login.py) | Pluggable logon step for the common SAP/IdP forms |
| [fiori/whoami.py](fiori/whoami.py) | Verifies which user the server thinks we are, and primes the session |
| [run.py](run.py) | One entry point for the sequential, parallel and batch run modes |
| [scripts/check_setup.py](scripts/check_setup.py) | Verifies this machine can run the suite, and says what to fix |
| [scripts/scan_for_internal_data.py](scripts/scan_for_internal_data.py) | Refuses to commit a real hostname, share path or password |
| [scripts/probe_launchpad.py](scripts/probe_launchpad.py) | Reports how this launchpad lets you reach an app |
| [scripts/probe_su53.py](scripts/probe_su53.py) | Walks SU53's "Display for Different User" path one step at a time |
| [scripts/probe_webgui.py](scripts/probe_webgui.py) | Dumps real SU53 / Gateway screens so you can fix selectors |
| [scripts/save_auth.py](scripts/save_auth.py) | Captures an SSO session for the single-user tests |
| [scripts/strip_input_credentials.py](scripts/strip_input_credentials.py) | Rewrites an input sheet without its credential columns |
| [scripts/run_batches.py](scripts/run_batches.py) | Runs a long campaign in slices, one process per batch |
| [scripts/run_parallel.py](scripts/run_parallel.py) | Runs workers in parallel, partitioned by test user |
| [scripts/combine_reports.py](scripts/combine_reports.py) | Merges a parallel run's per-worker reports into one |
| [scripts/probe_about.py](scripts/probe_about.py) | Dumps the About dialog for one row |

### The offline tests are worth keeping green

[tests/test_sap_parse.py](tests/test_sap_parse.py),
[tests/test_cases.py](tests/test_cases.py),
[tests/test_time_window.py](tests/test_time_window.py) and
[tests/test_result_csv.py](tests/test_result_csv.py) need no SAP system and run
in about a second. They cover the logic most likely to be silently wrong —
date-format handling, authorization-object matching, denial-phrase detection,
Gateway row attribution, and the result sheet's column layout.

Gateway attribution is tested against a grid captured from the live system, with
two rows for the test user and one for another user: the tests pin down that
another user's error is never attributed to this test, and that the same user's
error from a previous day does not count towards today's window. Both are
mistakes that would produce a confidently wrong `Failed`.

The phrase tests are subtle: `"No failed authorization checks found"` *contains* the
substring `"failed authorization check"`, and SAP's real denial message is
`"No authorization for company code 1000"`. A naive whole-screen substring
search gets both backwards, which would make real denials read as clean. The
parser classifies line by line with the clean phrase winning inside its own
line, and the tests pin that behaviour down.

They also cover the two text parsers that read the Web GUI footer, including the
non-breaking-space separator and the "Type = Transaction" ALV column that a
naive pattern mistakes for it. Those live in
[fiori/sap_parse.py](fiori/sap_parse.py) rather than in `webgui.py` precisely so
they can be tested against captured screens instead of a live system.

### Why there is a whole module just for waiting

`page.wait_for_load_state()` is nearly useless against Fiori. The HTTP document
finishes long before UI5 has booted, fetched its OData metadata, and rendered
the view, so a test that trusts it acts on an empty page.

[`wait_for_ui5()`](fiori/ui5.py) asks the UI5 runtime itself whether it is idle —
core booted, no dirty UIAreas, no in-flight requests, no visible busy indicator —
and requires three consecutive idle readings, because UI5 dips in and out of idle
between a view rendering and its model firing the next request.

## Other notes

- **Prefer `app_hash` over `tile`** when you are testing app-level authorization
  rather than tile assignment. Intent navigation ignores which space or page the
  tile sits on.
- **Classic apps run in an iframe.** SAP GUI for HTML and Web Dynpro apps mount
  as `<iframe class="sapUShellApplicationContainer">`.
  `WebGui.frame()` resolves this automatically; if you assert on such an app
  yourself, use `page.frame_locator(...)`.
- **UI5 DOM ids are generated and unstable** (`__button17`). Use roles and
  accessible names, not ids or deep CSS.
