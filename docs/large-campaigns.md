# Running a large campaign

At roughly a minute a row, a few thousand rows is days of wall clock. These are the three ways to survive that, and the measurements behind the advice.

## Running a large campaign in batches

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
driving dozens of batches from a script, a batch that quietly tests nothing and reports
success is the failure you would never notice.

Batches run **sequentially, never in parallel**, and that is deliberate. Two
browsers as two different SAP users would be fine; two as the *same* user is
not, because SAP sessions are sticky and the suite's whole guarantee is that a
case's evidence belongs to the user it names. Parallelising needs the matrix
partitioned by test user first.

Plan for the evidence, too: about **6 MB and 12 files per case**.

## Running in parallel, partitioned by test user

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

Users are packed heaviest-first, because the distribution is usually very
uneven, and round-robin would leave one worker running for hours after the
others had finished.

### A worked example

The table below is **not a property of the suite**. It is arithmetic on a made-up
sheet, written out so you can redo it for yours. Suppose:

* **10,000 rows**
* **about 65 seconds per row**, per worker
* **40 test users**, the busiest holding **800** rows and the lightest **80**

Serial is then 10,000 x 65 s, about **181 hours**. With W workers it is however
long the *longest partition* takes. And because a user is never split, the
floor is the busiest single user: 800 x 65 s, about **14.4 hours**, no matter
how many workers are started.

| workers | wall clock | note |
| --- | --- | --- |
| 1 | 181 h | |
| 4 | 45 h | |
| 8 | 23 h | |
| 13 | 14.4 h | floor — the busiest user, at 800 rows |

**A user is never split, so no number of workers beats the heaviest user.** Past
the point where each worker holds one user, more workers add load for nothing.

Run `python run.py list` against your own sheet and it prints the rows per user
and names that floor, so none of the numbers above have to be trusted.

This was only built after measuring that it is safe —
`scripts/probe_parallel.py` confirmed on the system it was developed against
that two concurrent Web GUI sessions as the **same super user** coexist (no
multiple-logon dialog, neither kills the other) and that each session's SU53
keeps its own target user after both have been filtered. That matters because
there is only **one** diagnostic user for the whole campaign — it comes from
`FIORI_SUPER_USER` — so
partitioning by test user does *not* separate the diagnostic sessions.
**Re-run that probe before trusting this on another
system** — a system with `login/disable_multi_gui_login` set would raise a
dialog whose options include terminating the other session.

Each worker gets its own report, because four processes appending to one CSV
would interleave half-written rows. They share one `FIORI_RUN_ID`, so all the
evidence lands in one folder and the parts can be matched up;
`combine_reports.py` merges them in TestID order and checks for duplicate
TestIDs (which would mean the partition leaked) and for missing rows.

### What parallelism does not fix

The Gateway error log is **system-wide**, and it is read without scrolling — a
dozen or so visible rows. With several workers running, every worker's traffic
arrives in that same log, so the visible history gets shorter the more workers
there are, and an entry can scroll off before it is read.

The main defence is to narrow the log at the **server**: the selection screen is
filled with this row's user and time window before the grid is read, so other
workers' rows are not on the page to crowd it off. That is the normal path, and
on it an empty grid genuinely means "no Gateway errors for this user in this
window".

The guard still exists for when that selection could not be applied — an
unrecognised selection screen, so the shared grid is filtered in Python after
the fact. There, if the oldest row on the page is newer than the window opened,
the page cannot prove an absence, and `Fiori_gateway_errorlog` reports
`Not Executed` instead of a `Passed` it has not earned. See
`gateway_page_covers_window` in [fiori/sap_parse.py](../fiori/sap_parse.py).

Finding entries is unaffected either way: they prove themselves whatever the
page covered. Only an absence needs the coverage check.

## Input and report are one format

The report is the input sheet's 22 columns, in the same order. Not a superset —
the same list, asserted by
[tests/test_result_csv.py](../tests/test_result_csv.py) against the example input,
so the two cannot drift apart.

That is only possible because the input carries no credentials. While it did,
there was always one column the report had to withhold, and the two formats
could never line up.

Two things it buys.

**A failure that is really an input defect is readable in one file.**
`SearchAppName` is the column that earns this. Apps are located by name, so when
a row fails with "app not found" that column is the string that was actually
searched for. On one sheet measured here it was **blank on every row**, which is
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
because SU53's own data ages out — which makes going back to the full sheet
and matching TestIDs by hand not a realistic recovery.

Since the report holds no credentials either, it can be handed to someone else
and re-run by them without their ever having held a password.

Set `FIORI_RESULT_TIMESTAMP=false` for a single fixed filename instead, which is
what a downstream job watching one path wants. In that mode the file is replaced
at the start of each run, or appended to if `FIORI_RESULT_APPEND=true`.

Screenshots carry their own timestamps already, so they never collide between
runs either.

---

[← back to the README](../README.md)
