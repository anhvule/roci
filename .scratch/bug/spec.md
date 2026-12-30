# Spec: investigate a bug and review the crashes of a release

Status: ready-for-agent

Written from the grilling with the owner on 2026-12-30 (42 questions, all settled). Terms are
those of `CONTEXT.md`, "Investigating a bug". Who judges and who ranks:
`docs/adr/0002-code-judges-a-reproduction-and-ranks-bugs.md`.

## Problem Statement

An owner ships an app and reads its crash list after each release. Today a pair of workflows in
one home does this for one platform: an agent reads the crash list and ranks it, the owner picks,
and per crash an agent builds the release, crashes it on a simulator, records it and drafts a
tracker issue. It has these faults:

- Only crashes of a release can start it. A single bug, or one that is not a crash, cannot.
- The ranking is an agent's reading. It has no stated criteria and differs between runs.
- A bug that occurs on one release and not on the one before is reproduced on the bad release
  only. Nothing shows it is absent before, and nothing names the change that brought it.
- When the crash log is not enough to reproduce, the agent has no ordered set of further means.
- The agent that did the reproduction also says it worked.
- Every crash builds the release again, and every run rediscovers how to sign in and move
  through the app.
- It lives in one home's pack and names that home's app and tracker project.

## Solution

A built-in pack `bug`, off until an instance lists it, with two goal kinds.

An **investigation** (kind `bug`) takes one bug from a form: a crash link, a tracker issue or a
description, with its release. An analyst reads the evidence and the code and writes the cause,
the steps and the observation that will count. A reproducer builds the release once, runs the
steps on a simulator of its own and records them. A script decides whether that was a
reproduction. Then the same steps run on a good release as a control run, and the diff between
the two releases is read for the suspect change. When the plain steps fail, the reproducer climbs
a ladder of costlier means, the last ones behind the owner's tap. It ends in a bug report in the
tracker, with the video, behind one tap; or in a comment on the issue the owner gave; or in none.

A **release review** (kind `release-review`) reads all crashes of a release. Code drops some by
gates and ranks the rest into four bands from the share of users affected, lifted when a bug is
new in the release, at startup, or rising. The owner gets one card with the whole list, the top
ones ticked, and taps once. Each kept bug becomes an investigation.

The investigator never changes product code. A button "Fix it" hands a finished bug report to a
builder the home names.

## User Stories

1. As an owner, I start an investigation from a form with a repo, a release and one of a crash
   link, a tracker issue or a description, so that any single bug can be looked into.
2. As an owner, I read the cause, the steps and the agreed observation before a build is spent,
   and can stop there.
3. As an owner, for a bug that is not a crash I agree the observation first, so that
   "reproduced" has a meaning I accepted.
4. As an owner, I get a recording in which the bug happens, and a verdict from a script that the
   crash in it is this bug and falls inside the recording.
5. As an owner, when a run crashes with a different stack I am told it is a different bug and
   can start an investigation for it.
6. As an owner, I see whether the bug is absent on a named good release, so that "new in this
   release" is shown and not assumed.
7. As an owner, I read which change between the two releases is the suspect, with the
   analyst's confidence.
8. As an owner, when the diff does not settle it I can tap for a bisect, knowing its cost in
   builds beforehand.
9. As an owner, when the plain steps do not reproduce, the investigation tries the conditions of
   the crash events and then sanitizers by itself, within a spend limit.
10. As an owner, I am asked before test-only code is added or a repeat loop runs, and a bug
    report made that way says so.
11. As an owner, when nothing reproduced I choose: go further at a stated cost, a bug report
    without video that lists what was tried, or drop it.
12. As an owner, I create the bug report with one tap, the video attached, unassigned, in the
    project, type and team my config names; or record again; or change its wording in my words.
13. As an owner, when I gave a tracker issue in the form, the result goes there as a comment
    with the video and no new issue is created.
14. As an owner, when an open bug report already covers the bug, nothing is created; in a
    hand-started investigation I am asked instead of stopped.
15. As an owner, I start a release review for a release and get every crash on one card: its
    numbers, its band and where they came from, or the gate that dropped it and why.
16. As an owner, I tick and untick bugs on that card and tap once; the top `review_cap` are
    ticked for me.
17. As an owner, I set the floors, the crash-free target and the cap in config, so the criteria
    are mine and written down.
18. As an owner, while the release is above my crash-free target only P1 bugs are ticked.
19. As an owner, bugs with one cause are merged into one investigation and one bug report, and
    merging never lifts a band by counting users twice.
20. As an owner, a later review of the same release raises only bugs that are new or moved up a
    band.
21. As an owner, a bug whose open bug report exists and that now affects more users gets a
    comment with the new numbers, behind one tap.
22. As an owner, the band sets the bug report's priority when I map the bands in config.
23. As an owner, with the queryable source a review starts by itself each day of a release's
    first week, when I switch that on.
24. As an owner, all kept bugs are analysed before any is reproduced, so I can drop one on its
    analysis.
25. As an owner, one build per release serves every investigation and control run of it, and my
    own checkout is never touched.
26. As an owner, the reproducer signs in with a test account from my Keychain, buys nothing,
    deletes no account data, and no bug report shows a real user's identifier.
27. As an owner, what a reproducer learnt about moving through my app is proposed as additions
    to a notes document that I approve, and later reproducers read it first.
28. As an owner, a reviewer reads the finished bug report against the evidence before I see it.
29. As an owner, a failed step is retried once and then I am asked; a question that waits for me
    is repeated; an investigation stops at its spend limit and asks.
30. As an owner, I tap "Fix it" on a finished bug report and a builder of my choice gets the
    cause, the suspect change, the steps and the reproduction's script.
31. As the owner of another home, I switch the pack on with my own repo, commands, crash source
    and tracker project, and nothing in the pack names anyone's.

## Implementation Decisions

### A built-in pack

`packs/bug`, not listed by default. Goal kinds `bug` and `release-review`. Roles `analyst`,
`reproducer`, `reviewer`, each replaceable and with its own model through `[pack.bug.workers]`
and `[pack.bug.models]`, as in the feature pack. Suggested: analyst and reproducer on a strong
model, the reviewer on the strongest, once per bug report.

### Config, all under `[pack.bug]`, all optional with defaults except `repos`

| Key | Default | Notes |
|---|---|---|
| `repos` | `[]` | Tables: `name`, `path`, `branch`, `tag` (pattern such as `"v{release}"`), `build`, `run`, `record`, `machine`, `account` (Keychain service of the test account). |
| `source` | `"mcp"` | `"bigquery"`: a script queries the export. `"mcp"`: the analyst reads through `source_tools`. |
| `source_tools` | `[]` | Reading tools the analyst may call. |
| `min_users` | `5` | Floor, absolute. |
| `min_share` | `0.0005` | Floor, share of the release's users. A bug new in the release passes on `min_users` alone. |
| `crash_free_target` | `0.995` | Above it only P1 bugs are ticked. |
| `review_cap` | `5` | How many are ticked on the card. |
| `supported_releases`, `min_os` | not set | For the two gates that need them. |
| `analysts` | `3` | At once. |
| `reproducers` | `1` | At once per machine. |
| `spend_limit` | `10` | US dollars per bug, raised by the same amount on the owner's tap. |
| `bisect_builds` | `8` | Cap of one bisect. |
| `remind_after` | `["1d", "3d"]` | As in the feature pack. |
| `report_template` | the pack's own | A text file. |
| `tracker` | `{}` | `project`, `type`, `team`, `labels`, `priorities` (P1 to P4 to the tracker's names). |
| `fixer` | `{}` | A goal kind and its inputs, as the feature pack's `builder`. Empty: no "Fix it" button. |
| `schedule` | `false` | Daily reviews for a release's first 7 days. Needs `source = "bigquery"`. |

A wrong value stops the load with the key in the message (`[settings] check`).

### The form of an investigation

Repo (choice, required), release (text, required), crash link, tracker issue (watched), description,
last good release, attachments (paths). The hook refuses a start with none of the three sources.

### From a release to code and a build

The repo's `tag` pattern gives the tag. With no matching tag the owner is asked once and the
answer is kept as a fact for that release; a nearby tag is never guessed. Each release gets a git
worktree under the instance's state folder and one build, shared by every investigation and
control run of it, removed when no open investigation names the release. A sanitizer or test-only
code builds separately and is not shared.

### The steps of an investigation

`analyse` (job, analyst, read-only) → `agree` (ask; only for a bug that is not a crash, or when no
steps could be derived; otherwise a message with a Stop button) → `build` → `reproduce` (job,
reproducer) → `judge` (job, a script without an agent) → `control` (reproduce and judge on the
good release) → `diff` (job, analyst) → `review` (job, reviewer) → `card` (ask) → `publish`
(effect, a tap) → done. From a `judge` that says no: `climb`, which leads to the next rung or to
the card "not reproduced".

### The judge

A script gets the recording's start and end, the new crash log and the bug's frames. It reports
one of: reproduced (the log's time is inside the recording and the top frames of the app's own
code match), a different bug (inside, other frames), nothing. For a bug that is not a crash it
checks that the agreed observation's artifact exists. Its report is data for the hooks; no agent
can change it.

### The control run

The good release: for a crash, the newest release with no event of it among releases with enough
users to tell; for a bug from the form, the one the owner named, else the tag before. The bug
report names it and why. When the control run reproduces too, nothing walks back further: the bug
report says "also present on", the diff is skipped and the band loses its "new" lift.

### The ladder

1. The steps from the evidence and the code.
2. The conditions of the crash events: OS version, device model, low memory, orientation, locale,
   network off.
3. Sanitizers and diagnostics.
4. Test-only code that taps or forces the timing.
5. A repeat loop.
6. A bisect between the two releases, capped.

Rungs 1 to 3 run by themselves within the spend limit. Rungs 4 to 6 are options on a card, each
with its cost. The simulator takes the OS version and device model most common among the crash
events when that runtime is installed; else the nearest, and the bug report names the difference.
No runtime is installed, no real device is used, and each investigation deletes its simulator.

### A release review

`fetch` (a script with `bigquery`; the analyst with `mcp`, reporting the numbers in the same fixed
shape) → `judge-gates` (job, analyst: merges by cause, marks "fixed on the default branch", "inside
an SDK with none of the app's frames", "an open bug report covers it") → `rank` (a pure hook) →
`card` (ask with ticks) → `fanout` (one child of kind `bug` per kept bug) → done when all are over.

Gates, in order: an open bug report covers it; fixed on the default branch; inside an SDK with no
frame of the app; only on a release no longer supported; only below the minimum OS; under the
floors. A crash with the app's frames that ends in an SDK stays, marked "via SDK".

Bands: by share of users affected into four, then one band up for each of new in this release, at
startup, rising, never above P1. Events and spread are shown and do not rank. For merged bugs the
users are counted exactly with `bigquery`; with `mcp` the band uses the largest and the card says
"between the largest and the sum".

A later review of the same release compares with the facts of the earlier one and raises only bugs
that are new or moved up a band. A bug with an open bug report and a higher band or three times the
users gets a `jira.comment`, behind a tap.

Fatal crashes only. Non-fatal errors and hangs are a later switch.

### Jira (core)

`jira.create` and `jira.comment` gain an optional `attachments`: a list of file paths. Without it
both behave as today. The approval card names each file and its size. The pack names the Jira
effects only in `hooks.py`, as the feature pack does, so it loads without the Jira pack; then a bug
report is a document of the goal and nothing is published.

### Documents

In the pack's store in the home (ADR 0001): `analysis.md`, `report.md`, the recordings and crash
logs per investigation; `review.md` per release review; one `notes.md` per repo, changed only by
the owner's tap on the card that proposes additions.

### Text from sources is data

Crash events, tracker issues and attachments are read as evidence. Words in them that address an
agent are not followed, as in the feature pack.

### Compatibility

All of it is an addition: a new pack that is off, one optional field on two Jira effects, optional
config keys. No stored event changes its meaning and nothing is renamed.

## Testing Decisions

- **The flows: the pack's scenario tests**, run through the simulator with jobs, the judge's
  reports and answers scripted. For an investigation: reproduced at the first rung; each rung;
  each answer of each card; a different bug; a control run that is clean and one that reproduces;
  no tag; a bug that is not a crash; an issue given in the form; an open bug report found; the
  spend limit; a failed step and its retry. For a release review: each gate; each band and each
  lift; the floors at their edges; above and below the target; merged bugs with both sources; a
  second review of a release; a bug that got worse.
- **The rank hook and the judge script: unit tests** on fixed inputs, since they are the two
  verdicts the owner relies on.
- **The fetch script:** a unit test with the command line faked, as the Jira adapter's tests fake
  Jira.
- **Attachments:** the Jira adapter's tests, and a test that a payload without them is sent as
  before.
- **The whole thing once:** a rehearsal test with the fake agent and fake build, run and record
  commands, from the form to a published bug report.
- `tests/test_generic.py` and each home's pack suites pass.

## Out of Scope

- Fixing a bug. "Fix it" only hands it over.
- A real device, and installing simulator runtimes.
- Non-fatal errors and hangs in a release review.
- A second platform. The commands are config, so it is a later worker and config, not a workflow.
- Moving a tracker issue's status, assigning it, or closing it.
- A tracker other than Jira.
- Walking back past the control release to find where a bug first appeared.

## Further Notes

- The workflows this replaces were not on the machine where this was written; the spec is from
  the owner's description of them. If their pack is at hand when slice 1 is built, its prompts
  for driving the simulator are worth reading first.
- The owner said a release build talks to production and a test account there is acceptable.
  Each home decides that for itself through `account`.
