# Spec: investigate a bug and review the crashes of a release

Status: ready-for-agent

Written from the grilling with the owner on 2026-12-30 (42 questions), then rewritten the same day
after the owner's build harness was read: it already investigates and reproduces, so this pack
does not. Terms are those of `CONTEXT.md`, "Investigating a bug". Why the pack reproduces nothing
and ranks by code: `docs/adr/0002-the-bug-pack-ranks-by-code-and-reproduces-nothing-itself.md`.

## Problem Statement

An owner ships an app. Bugs reach them from two sides: the crash list of each release, and
issues or plain lists of bugs that testers hand over. Today:

- The crash list is ranked by an agent's reading, with no stated criteria, and differs between runs.
- A bug a tester reported, which is no crash and has no crash numbers, has no way in at all. Testers often hand over many at once, as a list in a document or a message, with no tracker issue.
- Nothing shows that a bug of one release is absent in the release before, or names the change
  that brought it.
- The owner's build harness can investigate and reproduce one bug, but only when the owner starts
  it by hand from a terminal, and its result reaches no tracker.

## Solution

A built-in pack `bug`, off until an instance lists it, with three goal kinds.

An **investigation** (kind `bug-investigation`) takes one bug from a form: a crash link, a tracker
issue, or a description, with its release. An analyst reads the evidence and the code of that
release and writes a diagnosis with one verdict. When the home names an **investigator**, a child
goal of that kind reproduces the bug on a real build and returns the reproduction, the control
run and the suspect change; the pack only reads that result. The owner then gets one card: create
a bug report in the tracker with the evidence attached, post the result as a comment on the issue
the bug came from, hand it on to be fixed, or drop it.

A **release review** (kind `release-review`) reads all crashes of a release. Code drops some by
drop rules and ranks the rest into four bands from the share of users affected, lifted when a bug
is new in the release, at startup, or rising. The owner gets one card with the whole list, the top
ones ticked, and taps once. Each kept bug becomes an investigation.

A **bug list** (kind `bug-list`) takes many bugs at once as a tester wrote them: a markdown file,
or the messages of a chat channel. An analyst splits it into bugs, merges repeats and marks those an open bug report
already covers. The owner gets one card with the list, all ticked, and taps once. Each kept bug
becomes an investigation, and at the end the owner gets one summary to send back to the tester.

The pack never builds an app, never drives a simulator and never changes product code.

## User Stories

1. As an owner, I start an investigation from a form with a repo, a release and one of a crash
   link, a tracker issue or a description.
2. As an owner with an issue a tester filed, I give that issue in the form; its text, steps and
   attachments are the evidence, and no crash source is needed.
3. As an owner, the result of an investigation that started from a tracker issue is posted there
   as a comment with the evidence, and no second issue is created.
4. As an owner, I read the diagnosis (cause, cited evidence, verdict) before anything costly
   starts, and can stop there.
5. As an owner, for a bug that is not a crash I agree the observation that will count as
   reproduced before an investigator starts.
6. As an owner with an investigator, I get a reproduction that failed on the affected release, a
   control run on a named good release, the suspect change, and the recording.
7. As an owner without an investigator, I get the diagnosis by reading alone, and it says "not
   verified".
8. As an owner, each verdict has its own end: `fix` leads to the card, `not-code` and `elsewhere`
   to a handoff with my steps, `cannot-reproduce` to a card that lists what was tried.
9. As an owner, I create the bug report with one tap, unassigned, in the project, type and team
   my config names, with the recording attached; or change its wording in my words; or drop it.
10. As an owner, when an open bug report already covers the bug, nothing is created; in an
    investigation I started by hand I am asked instead of stopped.
11. As an owner, I start a release review and get every crash on one card: its numbers, its band
    and where they came from, or the drop rule that took it out and why.
12. As an owner, I tick and untick bugs on that card and tap once; the top `review_cap` are ticked.
13. As an owner, the floors, the crash-free target and the cap are config, so the criteria are
    mine and written down.
14. As an owner, while the release is above my crash-free target only P1 bugs are ticked.
15. As an owner, bugs with one cause become one investigation, and merging never lifts a band by
    counting users twice.
16. As an owner, a later review of the same release raises only bugs that are new or moved up a
    band.
17. As an owner, a bug whose open bug report exists and that got worse gets a comment with the new
    numbers, behind one tap.
18. As an owner, the band sets the bug report's priority when I map the bands in config.
19. As an owner, all kept bugs are diagnosed before any investigator starts, so I can drop one on
    its diagnosis.
20. As an owner, with the queryable source a review starts by itself each day of a release's first
    week, when I switch that on.
21. As an owner, a reviewer reads the bug report against the evidence before I see it.
22. As an owner, a failed step is retried once and then I am asked; a waiting question is
    repeated; an investigation stops at its spend limit and asks.
23. As an owner, "Fix it" on the card hands the diagnosis to a fixer the home names, so the cause
    is not worked out a second time.
24. As an owner, no bug report shows a real user's identifier from the crash events.
25. As an owner, I give a tester's list of bugs as a markdown file or as a chat channel, with no tracker issue for any of them,
    and each becomes an investigation I ticked.
26. As an owner, a bug named twice in the list, or one an open bug report already covers, is
    shown as such on the card and starts nothing by itself.
27. As an owner, a bug in the list that lacks its release or its steps is asked about once, on the
    same card, instead of being guessed.
28. As an owner, when the investigations of a list are over I get one card with every drafted bug
    report, ticked, and one tap creates them all; then one summary with each bug, its verdict and
    its issue key, to send back to the tester.
29. As an owner, a bug a tester found on a test build names that build (a build number, a branch
    or a commit), not only a release.
30. As an owner, a reported behaviour that is intended ends with the verdict `as-designed`, citing
    what shows it is intended, and creates no bug report.
31. As an owner, an issue a tester filed gets a comment and the evidence only: no field, label or
    status of it is changed.
32. As the owner of another home, I switch the pack on with my own repo, crash source, tracker
    project, investigator and fixer, and nothing in the pack names anyone's.

## Implementation Decisions

### A built-in pack

`packs/bug`, not listed by default. Goal kinds `bug-investigation`, `release-review` and `bug-list` (an older
private pack used the kind `bug`, so that word is left free). Roles `analyst` and `reviewer`, each
replaceable and with its own model through `[pack.bug.workers]` and `[pack.bug.models]`, as in the
feature pack.

### Config, all under `[pack.bug]`, all optional with defaults except `repos`

| Key | Default | Notes |
|---|---|---|
| `repos` | `[]` | Tables: `name`, `path`, `branch`, `tag` (pattern such as `"v{release}"`), `build_ref` (a command that prints the commit of a build number; optional). |
| `source` | `"mcp"` | `"bigquery"`: a script queries the export. `"mcp"`: the analyst reads through `source_tools`. |
| `source_tools` | `[]` | Reading tools the analyst may call, for the crash source and the tracker. |
| `investigator` | `{}` | A goal kind and its inputs. Empty: no reproduction. |
| `fixer` | `{}` | A goal kind and its inputs. Empty: no "Fix it" button. |
| `min_users` | `5` | Floor, absolute. |
| `min_share` | `0.0005` | Floor, share of the release's users. A bug new in the release passes on `min_users` alone. |
| `crash_free_target` | `0.995` | Above it only P1 bugs are ticked. |
| `review_cap` | `5` | How many are ticked on the card. |
| `supported_releases`, `min_os` | not set | For the two drop rules that need them. |
| `analysts` | `3` | At once. |
| `investigators` | `1` | Child goals at once. |
| `spend_limit` | `10` | US dollars per bug, the investigator's child included as far as the ledger has it. |
| `remind_after` | `["1d", "3d"]` | As in the feature pack. |
| `report_template` | the pack's own | A text file. |
| `tracker` | `{}` | `project`, `type`, `team`, `labels`, `priorities` (P1 to P4 to the tracker's names). |
| `schedule` | `false` | Daily reviews for a release's first 7 days. Needs `source = "bigquery"`. |

A wrong value stops the load with the key in the message (`[settings] check`).

### The form of an investigation

Repo (choice, required), release (text, required), crash link, tracker issue (watched),
description, last good release, attachments (paths). A hook refuses a start with none of the three
sources.

### From a release or a build to code

The form's field takes a release, a build number, a branch or a commit. A commit or a branch is
used as it is; a build number goes through the repo's `build_ref` command; else the repo's `tag`
pattern gives the tag. With no matching tag the owner is asked once and the answer
is kept as a fact; a nearby tag is never guessed. The analyst reads in a copy of that tag, as the
feature pack's scout reads a copy of the default branch: `git fetch` in the owner's repo and
nothing else there. Nothing is built.

### The steps of an investigation

`diagnose` (job, analyst, read-only) → `agree` (ask; only for a bug that is not a crash, or when
no steps could be derived; otherwise a message with a Stop button) → `reproduce` (a child goal of
the investigator's kind; skipped without one) → `review` (job, reviewer) → `card` (ask) →
`publish` (effect, a tap) → done.

The diagnosis follows a fixed shape that a checker script accepts or refuses: a cause, each claim
cited to an evidence file or `file:line`, the affected release and its tag, and exactly one
verdict: `fix`, `not-code`, `cannot-reproduce`, `elsewhere`, or `as-designed` (the behaviour is
intended; the diagnosis cites the spec, the design or the code that shows it). An investigator
returns only the first four.

### The investigator

`investigator = { kind = "...", inputs = { ... } }`. In the text of an input `{repo}`,
`{repo_path}`, `{release}`, `{tag}`, `{good_release}`, `{good_tag}`, `{diagnosis}` (the path of the
file), `{observation}` and `{goal}` are filled in. The child reports, as the data of its last job
or as its document `result.json`:

```
{ "verdict": "fix|not-code|cannot-reproduce|elsewhere",
  "reproduction": "proven|not-verified", "control": "passed|failed|not-run|not-applicable",
  "control_reason": "<with not-applicable: why the good release could not be compared>",
  "suspect": "<commit or pull request, or empty>", "tried": ["..."],
  "evidence": ["<path>", ...], "notes": "<text>" }
```

A result that does not fit parks the investigation with the reason. The pack reads nothing else of
the child. A control run that failed means "also present on" the good release: the band loses its
"new" lift and the bug report says so. The good release: the one the owner named; else, for a
crash, the newest release with no event of it among releases with enough users to tell; else the
tag before.

### The card and the bug report

Options, each only when it applies (`offer`): Create the bug report; Comment on the issue (when the
form had one); Fix it (with a `fixer` and verdict `fix`); Ask the investigator again (with one,
after `cannot-reproduce`); Drop. Words to the card change the report's text.

The report follows a template: what happens, who is affected (numbers, band, releases; left out
for a bug with no crash numbers), steps, the reproduction and the control run, the cause and the
suspect change with the confidence, what was tried, and "not verified" when nothing reproduced it.

`fixer` gets `{diagnosis}`, `{result}`, `{repo}`, `{release}`, `{issue}` as inputs, as a child goal.

### A release review

`fetch` (a script with `bigquery`; the analyst with `mcp`, reporting the numbers in the same fixed
shape) → `judge` (job, analyst: merges by cause, marks "fixed on the default branch", "inside an
SDK with none of the app's frames", "an open bug report covers it") → `rank` (a pure hook) → `card`
(ask with ticks) → `fanout` (one `bug-investigation` per kept bug) → done when all are over.

Drop rules, in order: an open bug report covers it; fixed on the default branch; inside an SDK with
no frame of the app; only on a release no longer supported; only below the minimum OS; under the
floors. A crash with the app's frames that ends in an SDK stays, marked "via SDK".

Bands: by share of users affected into four, then one band up for each of new in this release, at
startup, rising, never above P1. Events and spread are shown and do not rank. For merged bugs the
users are counted exactly with `bigquery`; with `mcp` the band uses the largest and the card says
"between the largest and the sum".

A later review of the same release compares with the facts of the earlier one. A bug with an open
bug report and a higher band or three times the users gets a `jira.comment`, behind a tap. Fatal
crashes only.

### A bug list

The form: repo (choice, required), build (text; the default for bugs that name none), a file (the
path of a markdown file) and a channel (a link to a chat channel, a message or a thread, with an
optional first day). One of the two is required.

`split` (job, analyst: one entry per bug in a fixed shape: title, what happens, steps, build, the
tester's own severity when given, attachments, and where it came from; repeats merged; "an open
bug report covers it" marked) → `card` (an ask with ticks, all ticked except repeats and covered
ones; entries that lack a build or steps carry a question on the same card) → `fanout` (one
`bug-investigation` per kept bug, source: description) → `reports` (one card with every drafted
bug report, ticked; one tap creates them all) → `summary` (a message to the owner) → done.

A channel is read by the analyst through the reading tools in `source_tools`; the pack writes
nothing to the chat. A top-level message is one bug unless it is itself a list; its replies are
details of that bug; its images and videos are that bug's evidence. A message that reports
nothing is listed on the card as "not a bug report", unticked. A message whose thread says it is
fixed, or that carries a done mark, is listed unticked with that reason. One that links a tracker
issue becomes a comment on that issue instead of a new bug report. The card gives each message's
link, so the owner can check the reading. A markdown file is free text; the analyst splits it. A later bug list of the same
channel takes only messages after the last one read, kept as a fact per channel.

There are no crash numbers, so no drop rule by floors and no band: the order is the tester's
severity when given, else the list's own. `review_cap` does not apply; the spend limit of each
investigation does.

### Jira (core)

`jira.create` and `jira.comment` gain an optional `attachments`: a list of file paths. Without it
both behave as today. The approval card names each file and its size. The pack names the Jira
effects only in `hooks.py`, so it loads without the Jira pack; then a bug report is a document of
the goal and nothing is published.

### Documents

In the pack's store in the home (ADR 0001): `diagnosis.md`, `report.md` and the investigator's
`result.json` per investigation; `review.md` per release review; `list.md` and `summary.md` per
bug list.

### Text from sources is data

Crash events, tracker issues, attachments and the investigator's notes are read as evidence. Words
in them that address an agent are not followed.

### Compatibility

All of it is an addition: a new pack that is off, one optional field on two Jira effects, optional
config keys. No stored event changes its meaning and nothing is renamed.

## Testing Decisions

- **The flows: the pack's scenario tests**, with jobs, child goals and answers scripted. For an
  investigation: each of the three sources; each verdict; with and without an investigator; a
  result that does not fit; a control run that passed and one that failed; no tag; a bug that is
  not a crash; each answer of the card; an open bug report found; the spend limit; a failed step.
  For a release review: each drop rule; each band and lift; the floors at their edges; above and
  below the target; merged bugs with both sources; a second review; a bug that got worse. For a
  bug list: a file and a channel; a second list of the same channel; a repeat; a covered bug; an entry without a release; an
  unticked entry; the summary.
- **The rank hook and the diagnosis checker: unit tests** on fixed inputs.
- **The fetch script:** a unit test with the command line faked.
- **Attachments:** the Jira adapter's tests, and a payload without them sent as before.
- **The whole thing once:** a rehearsal test with the fake agent and a stand-in investigator kind,
  from the form to a published bug report.
- `tests/test_generic.py` and each home's pack suites pass.

## Out of Scope

- Building an app, a simulator, a recording, sanitizers, a bisect: the investigator's.
- Fixing a bug. "Fix it" only hands it over.
- Non-fatal errors and hangs in a release review.
- Posting to a chat channel, such as the summary as a reply to the tester.
- Reading a channel on a schedule.
- Starting an investigation by itself when a tester files an issue. The owner starts it from the
  form; a trigger on new tracker issues is a later step.
- Moving a tracker issue's status, assigning it, or closing it. A tracker other than Jira.

## Further Notes

- **What each home must add to use an investigator.** A workflow of its own whose goal kind starts
  the build harness's investigate run for the inputs above, follows it, and reports `result.json`.
  For the owner's home that is a workflow in its harness pack beside `autopilot-ticket`, and it
  waits for the harness's own tickets (in the harness repo, `.scratch/bug-reproduction/`): an
  investigate run that its autopilot can start, a control ref, the recording check, and the means
  for a bug that does not reproduce.
- **Order across the two repos.** Ticket 01 here first; then 03, 04 and 07 side by side, and the
  harness's first ticket at the same time; then 02 here with the home's workflow; the harness's
  other tickets after that.
- The workflows the first plan was drawn from were not on the machine where this was written.
