# Web portal (shared runner)

A small web page for people who should not need Python, a terminal or a
password. One machine runs the suite for everybody; people upload a sheet,
press **Start**, and download one result sheet.

```
browser -> reverse proxy (sign-in) -> portal -> one run at a time -> suite -> SAP
```

## Simplest use: on your own computer

Each person can run the portal on their own machine, with no proxy, no sign-in
and no shared service: see the quick start in the [README](../README.md). It
listens on `127.0.0.1` only, so nobody else can reach it, and the diagnostic
account is typed on the plan page. To survive an accidental closure of the window, use
`python scripts/portal_ctl.py start` (also `status`, `stop`): it runs detached
with no window and logs to `portal_data/portal.log`. It does not survive logging
off or a reboot; `scripts/install_portal_service.ps1` does. Everything below this section is for the
shared-machine set-up.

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
- **The diagnostic account** is either the server's shared one
  (`FIORI_SUPER_USER` / `FIORI_SUPER_PASSWORD`) or one the person types on the
  plan page before pressing Start. A typed account is used for that run only,
  held in memory (never in the database, a file or a log), sent only over
  https, and forgotten when the run ends, is cancelled, or the service
  restarts. Sheets themselves must not carry `SuperUserID` /
  `SuperUserPassword` columns.
- Shows results only to the person who uploaded them. Another person's job
  looks like it does not exist (404).
- Keeps uploads and results for 14 days, then deletes them.
- Reports observations, not verdicts: `Not Executed` is not a pass.

## Set up the machine

1. `pip install -r requirements.txt -r requirements-web.txt` and
   `python -m playwright install chromium`.
2. Optionally put a shared diagnostic account in the **server's** environment
   or `.env` (never in the repo): `FIORI_SUPER_USER` and `FIORI_SUPER_PASSWORD`.
   Without it, each person must type one when starting a run.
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
| `FIORI_WEB_SHARED_ROOTS` | Optional comma-separated prefixes (e.g. `\\\\fileserver\\team`) that a shared screenshot folder must start with. Set it on a shared machine so people cannot point the service at arbitrary locations |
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

## Where screenshots go

The plan page asks: **Local** (the Output folder on the computer running the
service) or **Shared folder**. For Shared, type a full path
(`\\\\server\\share\\folder`). You must have access to it: the run saves with
your Windows account, and the service checks it can write there before the run
starts. The result sheet then cites that path. If the folder becomes unreachable
mid-run, the suite falls back to the local folder and says so, rather than citing
files that do not exist.

## SU53 logs for return code 4

SU53 holds only a user's latest failure and ages out. So whenever a row's SU53
shows **return code 4**, the run saves it right then, in the screenshot folder
you chose (Local or Shared):

- `su53_logs/<run>/SU53_<user>.csv` - one line per denial (object, return code,
  result, the time window searched), plus `SU53_<user>.txt` with the full SU53 text.
- The result sheet's **SU53 Log File** column cites that `.csv` for the row
  (blank when there was no code-4 denial).
- At the end the files are zipped as `su53_logs/SU53_logs_<session>.zip` in the
  same folder, and the job page offers the zip to download.

Users with no code-4 denial get no files. `FIORI_SU53_LOG_CODES` changes which
codes qualify (for example `4,12`). Gateway error logs are not kept; filter
them by timestamp.

## Headless or watching the browser

The plan page lets each person choose **run in the background** (default,
headless, can run in parallel) or **show the browser window** (headed, slowed a
little so it can be followed). Watching forces one row at a time, because
several windows fight over focus, so it is slower. The window opens **maximised** in a real Incognito window (a fresh, empty,
throwaway profile for each logon, deleted when it closes). Incognito alone does not stop Windows single sign-on from offering
your own account; the suite pins each session to the intended SAP user by
sending that user's credentials itself, so the correct user is used either way.
On a small screen (narrower than about 1600 px) a maximised window can make
Fiori collapse its tiles and search box, so use the background option for
results you will rely on. **Certificate box.** In a visible window Chromium may show "Select a certificate"
when the SAP server asks for a client certificate. On Windows the suite answers
it for you with **OK** (`fiori/cert_dialog.py`, using Windows UI Automation via `pywinauto`, installed by `requirements.txt`), so the run does not stall. OK
offers your own Windows certificate to the server; the suite still sends each
test user's credentials, but if the server prefers the certificate you could be
signed in as yourself, so check the user shown in a headed result. Set
`FIORI_CERT_DIALOG=cancel` to answer Cancel instead, or `off` to answer it
yourself. Headless runs never show the box. If the box is not being answered, read `Output/cert_dialog.log`: it says whether the watcher started, whether `pywinauto` is installed, and every time it clicked (`python run.py check` also reports a missing `pywinauto`). It only looks inside Playwright's own browser windows, and it clicks the box's OK/Cancel button; it never types into any window. A window can only appear on
the desktop of the account running the portal: use it when the portal runs on
your own computer, not on a shared server or a service with no desktop.

## Limits to know about

- A run is as long as the suite: roughly a minute per row, shortened by the
  parallel mode the plan picks. A big sheet occupies the machine for hours.
- Cancel stops the run and its browsers; rows already finished are lost from
  the result.
- This has not yet been run against a live SAP system; try a small sheet first.

## Example: nginx with single sign-on

nginx terminates https and asks an SSO helper (for example
oauth2-proxy in front of your
identity provider) who the caller is. Names below are placeholders.

```nginx
server {
    listen 443 ssl;
    server_name portal.example.net;
    ssl_certificate     /etc/nginx/tls/portal.crt;
    ssl_certificate_key /etc/nginx/tls/portal.key;
    client_max_body_size 6m;                  # the portal caps uploads at 5 MB

    location /oauth2/ {                       # the SSO helper's own endpoints
        proxy_pass http://127.0.0.1:4180;
        proxy_set_header Host $host;
    }
    location = /oauth2/auth {
        internal;
        proxy_pass http://127.0.0.1:4180;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
    }
    location / {
        auth_request /oauth2/auth;
        error_page 401 = /oauth2/sign_in;
        auth_request_set $user $upstream_http_x_auth_request_email;

        # Overwrite, never forward, whatever the browser sent.
        proxy_set_header X-Forwarded-User  $user;
        proxy_set_header X-Forwarded-Proto https;
        proxy_pass http://runner-machine.example.net:8080;
    }
    location = /health { proxy_pass http://runner-machine.example.net:8080; }
}
```

`proxy_set_header` replaces any value the browser supplied, which is what makes
the header trustworthy. Firewall the runner's port so only the nginx host can
reach it (`-ProxyAddress` in the installer script does this).

If your organisation already has a standard way to publish internal web apps
behind sign-in (an application gateway, an SSO reverse proxy), ask for the
same thing: *"publish http://runner-machine:8080 over https, require sign-in,
and pass the user's e-mail in the `X-Forwarded-User` header."*
