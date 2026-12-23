# Troubleshooting

Symptom first, because that is what you have. Each row names the probe script
that shows you what is actually on screen, which beats guessing at selectors.

| symptom | likely cause |
| --- | --- |
| Logs in as *you*, not the test user | Single sign-on. See [the SSO trap](adapting-to-your-system.md#the-sso-trap) — the suite guards against this and fails loudly rather than guessing |
| An app is reported missing that you can see | the launchpad reaches apps differently on your system. Run `python scripts/probe_launchpad.py` |
| `Authorisation check` is `Not Executed` | SU53 could not be scoped to the test user, after `FIORI_SU53_FILTER_ATTEMPTS` tries (default 3). Run `python scripts/probe_su53.py`. **SU53's data ages out within hours**, so re-run the row soon or the evidence is gone |
| A diagnostic transaction "did not open" | your diagnostic user may not be authorized for it |
| SU53 timestamps fall outside the window | clock offset between SAP and this machine. It is detected automatically; if the run printed a `[clock]` note, set `FIORI_SYSTEM_TZ_OFFSET_MINUTES` by hand |
| `declares Fiori App ID ... but the app that opened identifies itself differently` | the row's `SearchAppName` and its `Fiori App ID` name different apps. Fix whichever is wrong; `python scripts/probe_about.py --test-id <row>` shows what the app says about itself |
| A run stops before opening a browser, naming users | no password resolved for those users. See the `.env` section of the [README](../README.md) |
| Screenshots land locally when a share was configured | the share was unreachable when the run started. The run says so and keeps going, citing the local path so the report never names a file that does not exist |

## Before trusting an unusual result

[gotchas.md](gotchas.md) records each way this suite has previously reported
something confident and wrong — an unfiltered SU53 read as a clean pass, a
refused transaction that looked like success, a time window that reached into
the previous row. If a result surprises you, check there before acting on it.

## The probes

| script | shows you |
| --- | --- |
| `scripts/check_setup.py` | whether this machine can run anything at all |
| `scripts/probe_launchpad.py` | how this launchpad lets you reach an app |
| `scripts/probe_su53.py` | SU53's "for a different user" path, one step at a time |
| `scripts/probe_webgui.py` | the raw SU53 and gateway screens, for fixing selectors |
| `scripts/probe_about.py` | what an app reports about its own identity |

---

[← back to the README](../README.md)
