# Adapting it to your system

The suite finds SAP's Dynpro fields by label, and labels vary by release and language. This is what to check on a new system, in the order that saves the most time.

## Probe your system first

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

If a label in the dump differs from the ones in [fiori/su53.py](../fiori/su53.py) —
the "Display for Different User" toolbar text, or the user field in the popup it
opens — add it to the candidate tuple at the top of that file. Nothing else
needs changing. [fiori/gateway_log.py](../fiori/gateway_log.py) needs no labels at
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

## The SSO trap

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
[fiori/whoami.py](../fiori/whoami.py) calls `/sap/bc/ui2/start_up` — the
launchpad's own bootstrap service, which needs no special authorization — and
compares the `id` it returns with the intended user. A mismatch fails the test
immediately with both names. A role test that silently runs as somebody else is
worse than one that fails.

The verified user and their role are recorded in every `manifest.json`.

## The input file does not have to be UTF-8

It is maintained in Excel, which writes `cp1252` on a Windows machine, so both
are accepted — `utf-8-sig` first, `cp1252` as the fallback, and the run header
says which one was used.

This is not hypothetical tidiness. A real matrix of several thousand rows would not load at all:
it died on byte `0x96`, the en-dash in `Customer – 360° View`, with a
`UnicodeDecodeError` that named a byte offset and nothing else — no row, no
column, no hint that the encoding was the problem. There were 84 such bytes,
en-dashes and non-breaking spaces and degree signs in real SAP app names.

---

[← back to the README](../README.md)
