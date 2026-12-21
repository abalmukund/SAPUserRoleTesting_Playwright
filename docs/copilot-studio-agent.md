# Driving a run from a Copilot Studio agent

The goal: a teammate opens an agent in the Copilot app, answers a few questions,
and gets back one result sheet — without ever typing a password into a chat.

Read [the limits](#what-the-agent-cannot-do) first. They decide the design.

## The shape

```
 teammate ──chat──▶ Copilot Studio agent ──▶ Power Automate flow
                    (asks, explains,          (runs a desktop flow on
                     never sees secrets)       the teammate's machine)
                                                        │
                                                        ▼
   result sheet ◀── e-mail / OneDrive ◀── python scripts/guided_run.py run
                                           │
                                           └─ opens a console window; the SUITE asks
                                              for the passwords there, hidden, once
```

An agent in the cloud cannot run Playwright on a laptop, and cannot reach an
internal SAP system. Two things on the teammate's machine do that work:
**Power Automate Desktop** (to start something locally on request) and
**`scripts/guided_run.py`** (to decide how, run it, and gather the result).

## What the agent cannot do

* **It cannot run the suite itself.** It asks something else to.
* **It must not collect the passwords.** A chat transcript is stored, searchable
  and kept by whoever administers the environment, not by the person who typed
  it. The suite already asks for the test password, the diagnostic user and its
  password *itself*, on the local console, with echo off, once per run
  (`FIORI_PROMPT=1`). The agent's job is to say "a window will open; type your
  credentials there". Collecting them in chat would also contradict
  `.github/copilot-instructions.md`, which tells assistants never to ask.
* **It cannot see the SAP system.** It sees only what `guided_run.py` prints.

## What the teammate is asked in chat

| asked | why | secret? |
| --- | --- | --- |
| the input sheet | the test matrix | no — but it names real users, see below |
| which mode, or "recommend" | `auto` reads the sheet and decides | no |
| confirmation of the plan | rows, users, estimated hours, any warnings | no |
| *(nothing else)* | the passwords are typed into the console window | — |

The sheet itself should carry **no** passwords. `guided_run.py analyse` warns if
it does, without repeating the value. A sheet uploaded to a chat is retained by
the platform just as a typed password would be.

## `scripts/guided_run.py`

Every subcommand prints one JSON document, so a flow can read it.

```
python scripts/guided_run.py preflight
python scripts/guided_run.py analyse   --input PATH
python scripts/guided_run.py run       --input PATH [--mode auto] [--new-console]
python scripts/guided_run.py summarise --report PATH
```

| command | what it returns |
| --- | --- |
| `preflight` | is Python, Playwright and Chromium ready; are credentials already in the environment (**names and true/false only**, never a value) |
| `analyse` | rows, users, the busiest user, the recommended mode with its reasoning, and warnings |
| `run` | does the above, launches `run.py`, then merges every report written during the run into one sheet and summarises it |
| `summarise` | counts per observation and the first failing TestIDs |

`--dry-run` on `run` shows the plan and the exact `run.py` command and launches
nothing. `--new-console` opens the window the password prompt needs. Without it
the prompt appears in whatever console started the script, so use it whenever
the caller has no console of its own — which a desktop flow does not.

### How it chooses

| the sheet | recommendation |
| --- | --- |
| 25 rows or fewer | `sequential` |
| several users, none holding more than half the rows, and parallel at least 1.5x faster | `parallel`, with the **fewest workers** within 10% of the best achievable finish (never more than 8) |
| otherwise | `batches`, sized so one batch is about two hours |

Parallel splits by test user and never splits a user, so the busiest user is a
hard floor on wall-clock time. The reasoning is returned with the plan, so the
agent can show it rather than assert it. The thresholds are constants at the top
of the file.

### The result sheet

Sequential writes one report, batches one per batch, parallel one per worker.
`run` merges whatever was written during this run into
`Output/UserRole_Result_FINAL_<session>.csv`, in natural TestID order, and
names any selected row that produced no result. A TestID appearing in two parts
keeps the later one, which is the right reading of a re-run batch.

Remember the columns are **observations, not verdicts**: for a user who should be
denied, `Failed` is the evidence being looked for.

## Building the agent in Copilot Studio

The names of menus and settings change between releases; treat these as the
shape of the work and check the current labels.

1. **Create the agent** and give it the instructions in
   [the next section](#instructions-to-paste).
2. **Knowledge:** add `README.md` and everything in `docs/`. Copilot Studio does
   not read a GitHub repository directly, so upload the files or mirror them to
   a SharePoint folder. Mirroring keeps them current.
3. **Allow file upload** in chat, if your channel supports it, so the teammate
   can hand over the sheet.
4. **Add a tool** that calls a Power Automate cloud flow with the sheet and the
   chosen mode.
5. **The cloud flow** runs a **desktop flow** on the teammate's registered
   machine (attended), which executes:
   ```
   python scripts/guided_run.py run --input "<path>" --mode <mode> --new-console --result-json "<path>"
   ```
6. **Return the result.** Have the flow read the JSON, attach
   `collected.report` to an Outlook message to the requester (or save it to
   their OneDrive), and give the agent only `summary` — counts and a few
   TestIDs — to relay.
7. **Test** with a two-row sheet in `sequential` mode before anything larger.

### Instructions to paste

> You help colleagues run an SAP Fiori user-role authorization test suite.
> Explain how it works from the knowledge files. To start a run, ask for the input
> sheet, run the analysis, show the recommended plan with its reasoning and any
> warnings, and wait for an explicit yes.
>
> **Never ask for, accept or repeat a password, a diagnostic user ID, or any
> credential.** If the user offers one, stop them and say that the suite asks for
> it in a console window on their own machine, hidden, and that it should not be
> typed here. Tell them a window will open and what it will ask for.
>
> Report results as observations, not verdicts: for a user who should be denied,
> `Failed` is the evidence being looked for, and `Not Executed` means the step
> could not run, which is not a pass. Do not start a run of more than one row
> without confirmation. Never state anything the tool did not return.

## Things to settle before you build

These I could not verify, because they depend on your tenant:

* **Licensing.** Desktop flows need Power Automate Desktop and, for attended
  runs on a registered machine, a licence that includes it. Copilot Studio needs
  its own.
* **Data loss prevention.** Policies often block the connectors this uses. Ask
  your platform team early.
* **Passing a file to the desktop flow.** How an uploaded chat file reaches the
  machine varies by channel. If it is awkward, have the flow save it to a fixed
  OneDrive folder that the machine syncs, and pass that path.
* **Where results are stored.** The sheet holds real user IDs and the screenshots
  it points at show real screens. Send it only to the requester, or to storage
  with matching access.

## Guarding the privacy line

`tests/test_guided_run.py` asserts that the launcher gives the suite no
credential, that `preflight` reports presence and never a value, and that the
analysis warning does not repeat a password found in a sheet. If you change the
script, keep those green; they are the reason it is safe to put a chat in front
of this.
