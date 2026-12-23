# How it works

What the suite actually does to a Fiori system, and why each step is shaped the way it is. Read this before changing the navigation or the diagnostic steps -- most of it is the record of something that looked simpler than it was.

## How apps are reached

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
  from the two busy indicators [fiori/ui5.py](../fiori/ui5.py) already watched.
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
unfiltered SU53 is reported `Not Executed`, so at 5% one row in twenty loses
its authorization evidence — on a sheet of 10,000 rows that is about 500 of them
— and SU53's own data ages
out within hours, so re-running the row is the only recovery. Catching it inside
the run costs a few seconds; catching it afterwards is not possible.

### SU53 is a grid, so it is read row by row

This release's SU53 is an ALV listing *every* recorded check — 26 rows in a
typical capture — each with its own Date, Date/Time, Type, Application Name,
"Result of Authorization Check" and Object. Rows are parsed individually
([`parse_su53_rows`](../fiori/sap_parse.py)), anchored on the date/time cell. Note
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

### /IWFND/ERROR_LOG opens with no selection screen — you have to ask for one

It opens directly onto an ALV grid with Date, Time and User as columns and no
input fields anywhere. An earlier version tried to fill in user and date filters
on arrival, found nothing to fill, and reported `Not Executed`.

There *is* a selection screen; it is just not where you arrive. A **`Re-Select`**
button in the ALV toolbar reopens "Select Error Log Entries", which defaults to
today and all users and carries the fields that matter:

| field | what it is |
| --- | --- |
| `IP_USER` | user name |
| `IP_FDAT` / `IP_TDAT` | date from / to |
| `IP_FTIM` / `IP_TTIM` | time from / to |

Those are ABAP field names, not labels, and they are the names to address the
fields by — see *Dynpro labels are not text* below. The suite fills them in per
row, so the grid it then reads is already narrowed to one user and one time
window. That matters mostly for **evidence**: a failure screenshot of a filtered
log shows the user under test, instead of every user's traffic with the relevant
line somewhere in it.

If `IP_USER` is not on the screen — a different release, a different language —
the selection is **cancelled rather than submitted**, so an unrecognised screen
degrades to the behaviour below instead of filtering on the wrong field. The
report records which of the two happened.

The grid is **also read and filtered in Python**
([`parse_gateway_rows`](../fiori/sap_parse.py)). Rows arrive preceded by an
accessibility hint, with cells separated by tabs and newlines:

```
To select a row, press the space bar.
    145 <tab> 1 <tab> 07.12.2026 <tab> 16:13:36 <tab> OTHERUSER01
```

The parser anchors on the **date cell**, not on column positions, because ALV
columns can be reordered or hidden and a positional parse would then read the
wrong field.

Both filters matter, and for different reasons:

- **the user filter**, because the log is shared — another user's errors would
  otherwise be reported against this test (that `OTHERUSER01` row above is real,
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
System   EXA (200)      Client  200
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

## Why each user gets a fresh browser context

SAP sessions are sticky. Signing out of Fiori ends the ABAP session, but cookies
on the ICF path, SAML artifacts, and any `MYSAPSSO2` ticket can survive in ways
that log you straight back in as the previous user. A test that thinks it is the
super user while still carrying the test user's session produces evidence that
looks fine and means nothing.

So [fiori/sessions.py](../fiori/sessions.py) builds a new context per user and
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

## Why there is a whole module just for waiting

`page.wait_for_load_state()` is nearly useless against Fiori. The HTTP document
finishes long before UI5 has booted, fetched its OData metadata, and rendered
the view, so a test that trusts it acts on an empty page.

[`wait_for_ui5()`](../fiori/ui5.py) asks the UI5 runtime itself whether it is idle —
core booted, no dirty UIAreas, no in-flight requests, no visible busy indicator —
and requires three consecutive idle readings, because UI5 dips in and out of idle
between a view rendering and its model firing the next request.

---

[← back to the README](../README.md)


## When several tiles answer to one name

A name such as "My Situations" can match more than one tile ("My Situations" and
"My Situations - Extended"). The launchpad cannot say which one is the row's
`Fiori App ID`; the About dialog can, once an app is open. So:

1. Candidates are ranked: a tile whose whole text is the name, then one whose title
   is the name with a subtitle after it, then longer or looser matches.
2. If About then names a *different* app than the row's, the suite goes back, skips
   the tile it already opened, and tries the next best, up to four tiles in all
   (`fiori/reopen.py`). The diagnostic window is re-measured around the tile that
   is finally reported, so SU53 reads that app and not the wrong one.
3. Only a positive mismatch triggers this. An unreadable About, or an app that did
   not open at all, is never "fixed" by trying another tile. If no tile matches,
   `Fiori_App_ID_executed` is `Failed` and the evidence lists every tile tried.
