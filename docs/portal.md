# Web portal (shared runner)

A small web page for people who should not need Python, a terminal or a
password. One machine runs the suite for everybody; people upload a sheet,
press **Start**, and download one result sheet.

```
browser -> reverse proxy (sign-in) -> portal -> one run at a time -> suite -> SAP
```

## What it does and does not do

- Reads the sheet and shows a plain-language plan (rows, users, suggested mode,
  estimated time) before anything starts.
- Runs **one job at a time**. Every job drives the same launchpad with the same
  shared accounts and writes to the same `Output/` folder, so overlapping jobs
  would sign each other out. Others wait in line; each person may have 3 active.
- **Test-user passwords come from the sheet's `Test Password` column** (users
  can differ). They are accepted only over https (or loopback), are never
  shown, and the uploaded sheet is deleted the moment the run ends or is
  cancelled; never-started drafts are removed after a day. Optionally set
  `FIORI_DEFAULT_TEST_PASSWORD` on the server as a fallback for blank cells.
- Refuses a sheet that carries the diagnostic account (`SuperUserID` /
  `SuperUserPassword`): that account lives on the server only.
- Shows results only to the person who uploaded them. Another person's job
  looks like it does not exist (404).
- Keeps uploads and results for 14 days, then deletes them.
- Reports observations, not verdicts: `Not Executed` is not a pass.

## Set up the machine

1. `pip install -r requirements.txt -r requirements-web.txt` and
   `python -m playwright install chromium`.
2. Put the diagnostic account in the **server's** environment or `.env` (never
   in the repo): `FIORI_SUPER_USER` and `FIORI_SUPER_PASSWORD`. Without both the
   portal starts but refuses runs.
3. Check the suite first with `python run.py check`.
4. Start it: `python scripts/serve_portal.py` (127.0.0.1:8080, no sign-in,
   testing only).

## Sign-in and access

The portal does not hold passwords. Put it behind a reverse proxy that signs
people in (your organisation's single sign-on) and sets a header with the user
name, then start it with:

```
python scripts/serve_portal.py --auth header:X-Forwarded-User --host 0.0.0.0
```

Because sheets carry passwords, the proxy must terminate **https** and send
`X-Forwarded-Proto: https`; otherwise sheets with passwords are refused.

The header is trusted completely, so **the proxy must be the only way in**
(firewall the port). The server refuses a network address with `--auth none`.

| Setting (environment) | Meaning |
| --- | --- |
| `FIORI_WEB_USERS` | Comma-separated allow-list of user names; empty means anyone the proxy lets through |
| `FIORI_WEB_SECRET` | Fixed key for browser sessions; random per start if unset |
| `FIORI_WEB_DATA` | Where jobs are stored (default `portal_data/`, git-ignored) |
| `FIORI_WEB_RETENTION_DAYS` | Days to keep jobs (default 14) |

## Running it as a service

`scripts/install_portal_service.ps1` (run once, elevated) registers a startup
task and optionally a firewall rule limited to the proxy's address. Or use the Windows Task Scheduler ("at startup", run whether the user is logged on
or not) or a service wrapper such as NSSM, running
`python scripts/serve_portal.py --auth header:... --host ...` in the repo folder
as an account that holds the credentials. If the service restarts mid-run, that
run is marked **did not complete** and must be submitted again.

`GET /health` (no sign-in) reports job counts and whether the shared accounts
are configured, for monitoring. It never returns a value.

## Limits to know about

- A run is as long as the suite: roughly a minute per row, shortened by the
  parallel mode the plan picks. A big sheet occupies the machine for hours.
- Cancel stops the run and its browsers; rows already finished are lost from
  the result.
- This has not yet been run against a live SAP system; try a small sheet first.
