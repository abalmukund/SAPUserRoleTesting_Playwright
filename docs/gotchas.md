# Things that will bite you

Each of these produced a wrong result before it produced a fix. They are kept because the symptom is specific and the cause is not guessable from it.

## SU53 has no time-range selection

It shows the *most recent* failed authorization checks for a user. So the time
scoping is done from this side: the suite records wall-clock around step 2 and
asserts the timestamp SU53 reports falls inside that window.

If you need genuine server-side time filtering, `STAUTHTRACE` is the transaction
that has it. It needs the trace switched on and is heavier, which is why it is
not the default here.

## SU53 timestamps are on the SAP system clock

Not this machine's clock. If they differ and you do not say so, every `denied`
case fails with "no failed check inside the window" while the screenshots
plainly show the failure.

By default the offset is detected for you (`FIORI_SYSTEM_TZ_OFFSET_MINUTES=auto`):
the suite reads the system's time zone from `/sap/public/info` and compares it
with this machine, including daylight saving. It cannot see a server whose clock
simply runs fast or slow; the window padding (`FIORI_SU53_TOLERANCE_MINUTES`)
covers that. If that service is switched off on your system, the run says so and
assumes no difference: then set `FIORI_SYSTEM_TZ_OFFSET_MINUTES` to
(system time − local time) in minutes by hand. To find it on the first run:

```bash
# record the timestamps without failing on them
FIORI_ASSERT_SU53_TIMESTAMP=false python -m pytest tests/test_user_role_authorization.py
```

Then compare `su53.timestamps` against `time_window` in any `manifest.json`.
Transaction `STZAC` shows the system time zone directly.

## The time window must not reach into the previous row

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
`manifest.json`, and [tests/test_time_window.py](../tests/test_time_window.py)
pins the clamp down — including that the floor is shifted into system time
along with the window, which if missed clamps against the wrong instant and
looks perfectly plausible while doing it.

## Some authorization checks fail for everybody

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

## A tile's name is two elements, so searching for the whole name finds nothing

A name like `Where-Used List - Profit Centers` is not one string on screen. The
launchpad renders the **title** and the **subtitle** as two separate elements,
and that has a consequence which is easy to lose a day to:

| how you read the tile | what you get |
| --- | --- |
| `text_content()` | `Where-Used ListProfit Centers` — joined with **no space** |
| `inner_text()` | `Where-Used List\nProfit Centers` — the rendering, so a newline |

Searching for the name as written matches neither. The suite therefore treats
`<space><dash><space>` as a **title/subtitle separator**: it types the *title*
into the search box, then matches against a ladder of candidates, longest
first, so a specific name still beats a generic one. The last strategy compares
`inner_text()`, because that is the only reading where the element boundary has
collapsed back to a space.

Two things follow that are worth knowing:

* **Every dash variant counts** — hyphen-minus, en dash, em dash, figure dash,
  minus sign. A sheet maintained in Excel will contain several of them in the
  same column, often invisibly. A **soft hyphen** (U+00AD) deliberately does
  *not* count: it is a line-break hint inside a word, not a separator.
* **The name that was actually typed is written back** to `SearchAppName` in the
  report, so a row that found the wrong app shows you what it searched for
  rather than leaving you to guess.

The failure this fixes is specifically a *false* `Not Found`: the log would say
the app was not found and then list it among the apps on screen.

```
App Finder search for 'Where-Used List Profit Centers' returned no app
matching [...]. Apps shown: ['Where-Used List / Profit Centers']
```

A matcher that only ever read accessible names could not see what was rendered.
If you meet a name shape this gets wrong, `tests/test_search_result_matching.py`
is built from real captured tile markup and is the place to pin it.

## Confirming the app that opened is the app you declared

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

### A mismatch notifies; it does not fail the row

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
leaves `SearchAppName` blank on every row, and a matrix measured here had **135 app names that are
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
[fiori/result_csv.py](../fiori/result_csv.py), pinned offline.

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
[tests/test_about_dialog.py](../tests/test_about_dialog.py) pins the parsing down
offline against verbatim captures of both dialog shapes, and
`scripts/probe_about.py` dumps the dialog for one row if a new release moves
things around.

## A missing tile produces no SU53 entry, and that is correct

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

---

[← back to the README](../README.md)
