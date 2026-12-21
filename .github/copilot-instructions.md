# Copilot instructions — SAP Fiori user-role authorization testing

This repository drives a Playwright browser against an SAP Fiori launchpad, one
spreadsheet row at a time, and reports what each test user may and may not do,
with SU53 and `/IWFND/ERROR_LOG` as evidence. Read `README.md` for the full
picture; this file is what you need to **help someone run it safely**.

## Your job when someone asks for help running this

Walk them through it in this order, and stop at the first step that fails.

1. **Python 3.11 or newer.** `python --version`.
2. **Install:**
   ```
   pip install -r requirements.txt
   python -m playwright install chromium
   ```
3. **Create the two local files.** On Windows PowerShell `cp` may not exist, so use:
   ```
   Copy-Item .env.example .env
   Copy-Item Input\UserRole_Input.example.csv Input\UserRole_Input.csv
   ```
   On macOS or Linux use `cp`.
4. **Fill in `.env`** (how to get in) and `Input/UserRole_Input.csv` (what to test).
   Variables are documented inline in `.env.example`; the columns in the README.
5. **Verify without opening anything:** `python run.py check`
6. **See what would run:** `python run.py list`
7. **Prove it on one row first:** `python run.py sequential -k Test1-`
   The trailing `-` matters: `-k Test1` also selects `Test10`, `Test100`, …
8. **Only then** run more, see *Run modes*.

If they only want to confirm the install works, the offline tests need no SAP
system and no credentials:

```
python -m pytest tests/ --ignore=tests/test_user_role_authorization.py
```

## Run modes

| goal | command |
| --- | --- |
| one row, in order | `python run.py sequential -k Test1-` |
| every row, one browser | `python run.py sequential` |
| watch it work | `python run.py sequential --headed --slowmo 300 -k Test1-` |
| long run, resumable | `python run.py batches --size 100` |
| restart a batch run | `python run.py batches --size 100 --from 4` |
| fast, many users | `python run.py parallel --workers 4` |
| preview a partition | `python run.py parallel --workers 4 --dry-run` |

The browser is **headless by default**. `--headed` shows a window; don't combine
it with `parallel` — it opens one window per worker and they fight over focus.

`parallel` splits by **test user**, never by row, so the busiest user is a hard
floor on wall-clock time; `python run.py list` names it. Suggest `sequential`
first and `parallel` only when a full run is genuinely too slow. Around 8 workers
is the ceiling before contention costs more than it returns.

## Hard rules

These exist because a mistake here publishes credentials or real system data.

- **Never ask the user to paste a password into chat**, and never print, echo or
  log one. Passwords belong in `.env` (gitignored) or are typed at the prompt
  when `FIORI_PROMPT=1`. If asked to "show the config", show variable **names**
  and whether each is set, never values.
- **Never commit `.env`, anything under `Input/` except `UserRole_Input.example.csv`,
  anything under `Output/` except `UserRole_Result.sample.csv`, `evidence/`, or
  `auth/`.** They are gitignored; do not force-add them or edit `.gitignore` to
  loosen it.
- **No real hostnames, UNC share paths, SAP application-server names or real
  account IDs in any tracked file.** Use `example.net`, `example.invalid`, a
  `*.test` name, and placeholders like `TESTUSER`. Before proposing a commit run:
  ```
  python scripts/scan_for_internal_data.py --staged
  ```
  and treat any finding as a blocker, not a nuisance.
- **Do not put credentials in the input sheet.** Passwords come from the
  environment or the prompt; the sheet is a test matrix, not a password file.
- **Ask before a full run.** A large matrix can take many hours and logs in as
  many users. Confirm scope with the user; suggest `-k`, `--size` or `FIORI_USERS`
  to narrow it. A wrong password repeated down every row can lock accounts, so
  suggest one row first.

## Reading results

Each row gets five observations — `Login_Check`, `Fiori_App_execution`,
`Fiori_App_ID_executed`, `Fiori_gateway_errorlog`, `Authorisation check` — each
`Passed`, `Failed` or `Not Executed`. They are **observations, not verdicts**: for
a user who *should* be denied, `Failed` is the evidence being looked for. `Not
Executed` means the step genuinely could not run and is not the same as passing.

Earlier steps gate later ones: a failed login or a not-found app means the
authorization checks report `Not Executed`. See the README's *Which checks run when*.

For anything unexpected, start at `docs/troubleshooting.md` (symptom first),
and check `docs/gotchas.md` before concluding the code is wrong.

## When changing code

- Keep the offline suite green: `python -m pytest tests/ --ignore=tests/test_user_role_authorization.py`.
  It needs no SAP system. `tests/test_user_role_authorization.py` is the live flow
  and needs a real system; do not run it unprompted.
- Parsers are tested against **captured screen text and tile markup**. When a
  real screen is mis-parsed, add the captured text as a fixture and a test, with
  generic placeholder names, before fixing the parser.
- Dates and years must never be hardcoded in logic. A year baked into a regex or
  format string passes today and fails quietly on 1 January.
- Don't add a "pass" for a step that did not run. Prefer `Not Executed`.
- Tile names containing ` - ` are title + subtitle (two separate DOM elements);
  see `docs/gotchas.md` before touching name matching.

## Adapting to a different system

SU53 and `/IWFND/ERROR_LOG` field labels vary by release and language, and single
sign-on can silently log in as the wrong user. Before a first run on a new system,
read `docs/adapting-to-your-system.md` and use the probes in `scripts/`
(`probe_webgui.py`, `probe_launchpad.py`, `probe_about.py`, `probe_su53.py`).
