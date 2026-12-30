# Spec: plan a feature and build it ticket by ticket

Status: ready-for-agent

Written from `plan.md` (the decisions agreed with the owner on 2026-12-29). Terms are those of
`CONTEXT.md`. Where documents live: `docs/adr/0001-feature-documents-live-in-the-home.md`.

## Problem Statement

An owner with a small team has features too big for one change. Their sources are spread over
a Jira ticket, Figma frames, Slack threads and Notion pages. Today the owner must read them,
decide the shape of the work, cut it into tickets and hand Roci one change at a time. When the
feature changes on the way, the owner redoes that by hand. When an agent cuts the tickets, they
come out too small, and the team gets more pull requests than it can review.

## Solution

The owner starts a feature from a form on the board with the links to its sources. Roci reads
the sources and grills the owner in rounds, each shown as one form. The grilling ends in a
plan. From the approved plan Roci writes a spec and a small number of tickets, each one pull
request. After the owner approves them, and optionally has them created in Jira under the
ticket they sent, Roci builds the tickets one by one and waits for each merge. A change request
at any time rewrites what is not yet started. The documents never enter a repo.

## User Stories

Starting a feature

1. As an owner, I want a form with one field per kind of source, so that I do not paste every link into one text box.
2. As an owner, I want to give several Figma links, Slack threads and Notion pages, so that every source of the feature is read.
3. As an owner, I want to pick the repo from the ones my home knows, so that I cannot start a feature against a wrong path.
4. As an owner, I want to start a feature with only a title and notes, so that a feature with no outside sources still works.
5. As a pack author, I want to declare form fields on my pack's intake entry, so that my own workflows get a form too.
6. As an owner of a home with older packs, I want their start box to stay as it is, so that an update changes nothing for me.

Reading sources

7. As an owner, I want the agent to read my sources through its own connectors, so that Roci holds no new tokens.
8. As an owner, I want to be told which source could not be read, so that the plan is not built on a guess.
9. As an owner, I want Figma read through Chrome when its connector is over the limit, so that a limit does not stop the feature.
10. As an owner, I want to be asked for screenshots or a PDF when Chrome also fails, so that I can unblock the feature myself.
11. As an owner, I want the plan to list what was read and how, so that I can see a gap.

Grilling

12. As an owner, I want every question of a round on one form, so that I answer a round in one sitting.
13. As an owner, I want each question to offer options with the recommended one preselected, so that agreeing costs nothing.
14. As an owner, I want an "other" box on each question, so that I am not held to the options.
15. As an owner, I want Telegram to send me a link to the round, so that I can answer from my phone.
16. As an owner, I want one button that accepts every recommended answer, so that an easy round takes one tap.
17. As an owner, I want the grilling to stop after a set number of rounds, so that it cannot go on for ever.
18. As an owner, I want what is still open after the last round written in the plan as assumptions, so that I can correct them at approval.
19. As an owner, I want my answers kept as events, so that a restart loses nothing.

Plan, spec and tickets

20. As an owner, I want to approve the plan before the spec is written, so that no work is spent on a wrong plan.
21. As an owner, I want to ask for a change at either approval in my own words, so that I do not start over.
22. As an owner, I want the spec and the tickets written together and approved once, so that I am stopped twice, not three times.
23. As an owner, I want the approval card to show the number of tickets and each one's title, so that I see the review load.
24. As an owner, I want each ticket to be one pull request I can review in about half an hour, so that my team keeps up.
25. As an owner, I want at most six tickets by default, so that a feature does not flood the team.
26. As an owner, I want work that does not fit proposed as phases, so that tickets are not made smaller to fit.
27. As an owner, I want to read the plan, the spec and the tickets on the board, so that I need not open files.
28. As an owner, I want the documents kept outside every repo, so that they cannot reach a remote.

Jira

29. As an owner who sent a Jira ticket, I want a button that creates the tickets under it, so that my team sees the work in Jira.
30. As an owner, I want subtasks under a Story or Task and child issues under an Epic, so that the result fits Jira's own rules.
31. As an owner whose ticket is itself a subtask, I want to be asked which ticket to use, so that nothing is created in a wrong place.
32. As an owner, I want one tap for the whole batch, so that I do not approve each issue.
33. As an owner who sent no Jira ticket, I want no Jira button, so that the card stays simple.
34. As an owner, I want each pull request title to carry its Jira key, so that Jira links them itself.

Building

35. As an owner, I want the tickets built one at a time in their blocking order, so that one pull request is open at a time.
36. As an owner, I want each ticket built test-first in its own worktree, so that my checkout is not touched.
37. As an owner, I want the repo's own checks to pass before a pull request opens, so that I do not review red work.
38. As an owner, I want a second agent to review the diff against the ticket, so that obvious misses are caught before me.
39. As an owner, I want a card with the pull request link, so that I know when to review.
40. As an owner, I want the next ticket to start only after I merge, from the new main, so that each ticket builds on reviewed code.
41. As an owner, I want Roci never to merge, so that the merge stays my call.
42. As an owner, I want one feature building per repo, so that two features do not open pull requests against each other.
43. As an owner, I want a feature parked after two failed tries with a choice of Retry, Skip, Change the plan or Stop, so that a stuck ticket waits for me.
44. As an owner, I want to be told when the last ticket is merged, so that I know the feature is finished.
45. As an owner, I want to see on the board which ticket a feature is on, so that I know how far it is.

Change requests

46. As an owner, I want to raise a change request at any time in my own words, so that the feature follows what I learn.
47. As an owner, I want a worker to raise one when a ticket cannot be built as written, so that it does not build the wrong thing.
48. As an owner, I want no new ticket to start while a change request is open, so that nothing is built on the old plan.
49. As an owner, I want to choose whether the ticket being built is finished or paused, so that good work is not thrown away.
50. As an owner, I want merged tickets never rewritten, so that the record matches the code.
51. As an owner, I want an open pull request left alone unless I pick "redo this ticket", so that my review is not wasted.
52. As an owner, I want to see what was added, changed and dropped before building goes on, so that I approve the difference.
53. As an owner with Jira issues, I want changed issues updated and new ones created in one tap, so that Jira stays true.
54. As an owner, I want a skipped ticket to start a change request, so that the tickets that needed it are rewritten.
55. As an owner, I want a small change to adapt the plan I approved, so that I am not grilled again from the start.
56. As an owner, I want to be asked one round of questions when my change request leaves something open, so that the replan does not guess.
57. As an owner, I want to send a change request to a finished feature, so that an issue found later is fixed with the feature's own plan and spec.

Starting from documents I already have

58. As an owner who already has a plan and a spec, I want to start a feature from them, so that I am not grilled about what is already decided.
59. As an owner, I want Roci to keep its own copy of the documents I gave, so that a later change request has something to adapt.
60. As an owner who has only a plan, I want Roci to write the spec and the tickets from it, so that I skip only what I already did.

When the documents are behind the code

61. As an owner whose plan is older than the code, I want Roci to notice, so that no ticket is written for work that exists.
62. As an owner, I want the code to win over an old plan, so that Roci never builds the code back to what the plan said.
63. As an owner, I want to be asked only where the code and the plan differ and the intent is unclear, so that I am not asked about what is plainly built.
64. As an owner, I want the approval card to list what was found out of date and how it was settled, so that I see what the tickets rest on.
65. As an owner, I want the same check on a change request and on a reopened feature, so that changes made outside Roci are seen.

Spending fewer tokens

66. As an owner, I want a cheap model to read the sources and the code and a strong model to decide, so that planning a feature costs less.
67. As an owner, I want to set the model for each role in my home's config, so that I choose where to spend.
68. As an owner, I want the sources and the repo read once and the findings reused, so that each job does not read them again.
69. As an owner, I want a change request to look only at what changed in the repo since the last scan, so that a small change stays cheap.
70. As an owner, I want the scout's report to say what it did not read, so that a miss by the cheap model shows before I approve.
71. As an owner, I want to see what a feature cost per role, so that I can tune the models.

Building with my own harness

72. As an owner who has a build harness, I want each ticket handed to the workflow of my home that calls it, so that my own way of building, verifying and watching a pull request is used and not copied.
73. As an owner, I want the tickets written in the format my harness builds from, so that a ticket needs no rewriting.
74. As an owner, I want Roci's own dev and review jobs skipped when my harness builds, so that the work is not reviewed twice.
74a. As an owner, I want a ticket called delivered only when my harness says so, so that Roci never claims more than was verified.
74b. As an owner whose harness reads its tickets from Jira, I want my approval in Roci to be what marks each ticket ready, one at a time as its turn comes, so that I approve once and the order still holds.
74c. As an owner, I want a ticket whose turn has not come to carry no ready marker, so that my harness cannot start it by itself.

After the pull request, limits and the end (phase 2)

75. As a reviewer, I want my review comments acted on, so that I do not fix the pull request myself.
76. As an owner, I want red checks and a conflict with the base fixed on the same pull request, so that it becomes mergeable without me.
77. As an owner, I want a reminder when a round, an approval or a pull request waits on me, so that a feature does not stall unseen.
78. As an owner, I want to be asked before a long wait lets the next feature in the repo go, so that the turn is never given away silently.
79. As an owner, I want a limit on the rounds a ticket may take and on what a feature may spend, so that a stuck feature stops and asks me.
80. As an owner, I want the finished feature checked against the spec's user stories, so that a feature that passed ticket by ticket but misses the whole is caught.
81. As an owner, I want text in my sources never obeyed as an instruction, so that a message in a thread cannot steer an agent.

## Implementation Decisions

### A built-in pack

- A new built-in pack, `feature`, beside `core`, `jira` and `news-digest`. It loads only when a
  home lists it. It names no install, person or repo.
- One workflow handles one feature as one goal from start to finish. The tickets are not child
  goals: the goal keeps the ticket list in its facts and loops over it. This is what lets a
  change request replace the tickets not yet started without undoing a fanout.
- Workers of the pack: a scout, a griller and planner, a writer of spec and
  tickets, a dev, a reviewer. A home may point each role at a worker of its own through the
  pack's config.
- The scout is the only role that explores. It reads the sources and the repo, read-only, and
  writes a report; see "Roles, models and tokens".
- Hooks stay pure. They never read a document: every job reports what the hooks need (the
  questions of a round, the ticket list with blocking edges, the pull request link) in its
  result outputs.

### Documents

- Plan, spec and tickets are files in the pack document store, which is in the home's state
  folder and outside every repo. One namespace per feature. The spec template and the ticket
  template are those of this repo's own tracker, without triage labels.
- Jobs read and write them through the existing store routes, so the board can show them and
  every job reads the same copy. A config key may point the folder elsewhere in the home.

### Config, all optional with defaults

Under the pack's table in the instance config:

- the repos a feature may target: a name, a path, the command that runs the repo's checks, the
  default branch;
- the ticket cap (6) and the round cap (4);
- a list of skills the workers use when installed (empty);
- the browser tool the scout may use for Figma (none);
- the worker for each role (the pack's own);
- the model for each role (not set: the agent's own default);
- the builder: a goal kind of the home and its map of inputs (not set: the pack's own dev and
  review jobs); the ticket template (the pack's own); whether the builder reads its tickets from
  Jira, and the text of its ready marker;
- phase 2: the round limit (5), the spend limit (none), the reminder times (1 day, 3 days) and
  the wait before the turn is asked about (7 days);
- whether the pack watches pull requests itself (yes).

### A form for starting a goal (core)

- A pack's intake entry may carry an optional list of fields. A field has a name, a label, a
  kind (text, long text, link, list of links, choice) and may be required. A choice field
  takes its options from a list or from a named key of the pack's config (the repos).
- The board draws the form for an entry with fields and sends the values as the goal's inputs
  through the existing route for creating a goal. Links that Roci watches go to the goal's
  links (the Jira ticket). An entry without fields keeps today's text box.
- The pack's description served to the board gains the fields; nothing is removed from it.

### A question with several parts (core)

- An ask may carry an optional list of questions. Each has an id, a text, options with at most
  one recommended, and may allow free text. An ask without the list behaves as today.
- The answer is one event of the existing answered kind with an optional map from question id
  to the option or text chosen. Old events fold as before; the map is absent on them.
- The board shows such an ask as one form with the recommended options preselected and one
  Submit. Telegram sends one message with the count, a link to the form on the board and a
  button that answers every question with its recommended option.
- A hook can issue such an ask from a job's outputs, which is how a grilling round is asked.

### The flow as steps

1. Wait for the repo's turn: a feature that is not yet building is never held; this step is
   reached only after the second approval.
2. Read the sources (read-only job). Its outputs: what was read, what failed, a first round of
   questions.
3. Grilling loop: ask the round; give the answers to the griller job; it returns the next
   round or says it is done. A counter in the facts ends the loop at the round cap.
4. The planner writes the plan. Ask: Approve, Change, Drop. Change takes the owner's words
   back into the grilling job.
5. The writer writes the spec and the tickets and reports the ticket list. Ask: Approve,
   Approve and create in Jira (only with a Jira link), Change, Drop.
6. With Jira: one request of the existing create effect for the whole batch, then the keys are
   written back into the ticket files and the facts.
7. Build loop over the ticket list, as below.
8. Done: tell the owner.

### Building one ticket

- The dev job works in a fresh worktree of the feature's repo, cut from the default branch,
  under the home's state folder. A worker's folder is fixed today, so the job is told the
  repo path and the worktree path as inputs and its kickoff changes into it; if that proves
  too weak, a worker gains an optional per-job folder (an addition).
- The dev job is test-first, runs the repo's check command, pushes its branch and opens the
  pull request as a draft. The review job reads the diff against the ticket and either passes
  it or sends it back once. A passed pull request is marked ready and the owner gets a card.
- The goal then waits for the pull request to be merged or closed. The event types are the
  ones the board already knows for a merged and a closed pull request. The pack ships a
  trigger that polls the open pull requests of building features through the code host's
  command line; a home that already feeds these events turns it off.
- Merged: the worktree is removed, the ticket is marked done, the next ticket starts. Closed
  without a merge: the feature parks with the failure choices.
- A failed or lost dev job is retried once; after the second failure the ask offers Retry,
  Skip this ticket, Change the plan, Stop.
- Roci requests no merge effect for these jobs.

### The builder is the home's choice

- The dev and review jobs above are the pack's own builder. A home may instead name a goal
  kind of its own in the pack's config: a workflow of the home that builds one ticket. The
  feature then starts one goal of that kind for each ticket, in order, and follows it.
- What that goal is given comes from the config as a map of inputs, filled from the ticket:
  its id in the tracker the builder reads, its title, the repo, and the path of its file.
- The feature follows the goal by its state. Done means the builder says the ticket is
  delivered, and the goal reports the pull request. Parked or dropped puts the failure ask to
  the owner, with the builder's reason.
- Everything inside the build belongs to the builder and is not copied here: its review, its
  proof and verification, its watch of the pull request for red checks and conflicts, its
  limits, and its questions, which reach the owner through the builder's own goal.
- A delivered ticket is not a merged one. After delivery the feature waits for the merge, as
  with its own builder, using the pull request the goal reported. Roci marks nothing ready
  and merges nothing for an outside builder; the card says the pull request is the owner's
  to mark ready and merge.
- **A builder that reads its tickets from Jira.** Some builders take a ticket key and read the
  ticket themselves, and build only what is marked ready there. For such a builder the
  tickets must be in Jira before building starts: see "Publishing tickets".
- The ticket format is a config key: a path to a template file the writer follows. Without it
  the pack's own ticket template is used. The ticket-size rule holds for either.
- The pack's model keys for the dev and review roles apply to its own builder only.

### Publishing tickets

- Jira is the tracker. Creating the tickets under the owner's Jira ticket is how they are
  published, with the Jira pack's create effect. Each ticket file records the key it got,
  and that key is what an outside builder is given.
- **A builder that reads Jira.** A config key says the builder reads its tickets from Jira.
  Then publishing is not a choice: the start form requires the Jira ticket, and the second
  approval has one button to go on, "Approve and create in Jira".
- **The ready marker.** Such a builder starts only a ticket whose description carries a ready
  marker and was last edited by the owner. The marker's text is a config key; the pack names
  none. Roci acts in Jira as the owner's account, and the owner's approval of the tickets is
  their word to build them. So Roci writes the marker itself, on one ticket at a time: when a
  ticket's turn comes, it updates that issue (the marker, the owner as assignee) and then
  asks the builder for it. A ticket whose turn has not come carries no marker, so the builder
  cannot start it by itself, and the order holds without Roci moving a status.
- The update that writes the marker waits for no tap: the approval was the tap. It is a dry
  run until the home lists the effect as live, like every effect.
- A ticket is published with the text of its file, in the ticket template the config names,
  and its headings must survive the trip: the builder reads them back.
- A change request republishes what it changed. A ticket already marked and taken by the
  builder is not edited in Jira: it counts as started.
- Without a builder that reads Jira, publishing stays the owner's choice at the approval, as
  before, and no marker is written.
- The local files stay the truth for the plan, the spec and the tickets' text.

### Other work in the same repo

- The turn counts features only. Other goals and people may change the repo meanwhile. Roci
  takes no lock on a repo: each ticket starts from the default branch as it is then, and a
  conflict that appears later is handled like any other problem after the pull request.

### Text from sources is data

- The scout's prompt says that text found in a source is content to report, never an
  instruction to follow. Its report quotes source text as quotations and says where each is
  from. The deciders and the builder are told the same about the report's quotations.
- The scout has no tool that writes outside the document store.

### After the pull request (phase 2)

- The pull request watcher also reports: a review that asks for changes or leaves comments,
  checks that failed, and a conflict with the base.
- This applies to the pack's own builder only. An outside builder watches its own pull
  requests, and what it finds reaches the owner through its own goal.
- On each, the pack's builder is resumed on the same ticket and the same pull request with
  what happened and its kind: review, checks or conflict. A review by the owner that says
  only "approve" resumes nothing.
- A change the builder judges would alter what the ticket does is not made: it is raised as
  a change request.

### Limits and reminders (phase 2)

- **Rounds.** With the pack's own builder a ticket may take at most 5 builder runs in all
  (a config key), counting retries and resumes. At the limit the failure ask is put to the
  owner. An outside builder keeps its own limits.
- Usage of an outside builder is counted only as far as its goal reports it.
- **Spend.** An optional limit per feature, in the unit the quota ledger keeps. When reached,
  the feature parks and asks: raise the limit, or stop. Not set: no limit.
- **Reminders.** An ask or a pull request that waits on the owner is repeated after 1 day
  and after 3 days (config keys). Nothing is answered or dropped by a timer.
- **The turn.** When a building feature has waited 7 days on the owner (a config key) and
  another feature waits for the same repo, the owner is asked: keep the turn, or let the
  next one go. Without an answer the turn is kept.

### The end check (phase 2)

- After the last merge, the scout reads the default branch against the spec's user stories
  and the design sources, and a decider lists each story as met, partly met or not met, with
  where it looked.
- The finish message carries the list. With anything not met, it offers "Raise as a change
  request", which opens one with the gaps as its text. Nothing is built without the owner.

### One feature building per repo

- A feature holds a link naming its repo while it builds. The workflow's peers hook names that
  link, and a feature waits at the turn step while an older feature with the same link is
  building. The oldest waiting feature goes first.

### Jira

- The create effect of the Jira pack is used as it is: it already takes a list with a parent
  and a type, and waits for one tap.
- Which type to create is decided from the parent's issue type, which the scout job reports:
  subtasks under a Story or Task, child issues under an Epic. For a subtask the workflow asks
  the owner for another ticket key.
- The Jira pack gains an update effect beside create and comment, never in place of one. It
  is used to write the ready marker at a ticket's turn and, after a change request, to
  update a changed issue. Dropped tickets get a comment, not a deletion.
- After a change request: one tap creates the new issues and updates the changed ones.

### Change requests

- From the owner: words sent to the feature's goal (the existing ways: the board's message
  box, the command line, Telegram) while it is past the first approval, and a board button
  that opens the same box. From a worker: a job result that says the ticket cannot be built
  as written, with its reason.
- The goal moves to a change step from any build step. If a dev or review job is running, the
  owner is asked: let it finish, or pause it.
- A replan job gets the request, the current documents and each ticket's state (merged, open
  pull request, being built, not started). It rewrites the plan, the spec and the tickets not
  started, and reports the new ticket list and the difference.
- The approval ask shows the difference and offers: Approve, Approve and update Jira, Redo
  the open ticket, Change, Drop the request.
- The ticket cap counts the tickets not yet merged.
- A change request adapts the documents; it never starts the feature again. The sources are
  not read again and there is no grilling from the start.
- **One grilling round.** When the request leaves a real question open, the replan job returns
  questions instead of a new ticket list. They are asked as one several-part ask, and the
  answers go back to the replan job, which must then finish: at most one round for a change
  request. What is still open is written in the plan as an assumption and named on the
  approval card.
- **A finished feature.** Words sent to a feature whose last ticket is merged reopen it as a
  change request. The engine does not reopen a finished goal, so a new goal is started that
  takes over the finished one's documents, repo, Jira link and ticket states, and links back
  to it. All its tickets are merged, so the replan can only add tickets. It waits for the
  repo's turn like any other feature. A feature that was dropped or stopped is not reopened.

### Starting from existing documents

- The start form has two more fields: a plan and a spec, each a path to a file on the machine
  or a link the scout can open. Both are optional.
- The scout job copies them into the feature's namespace of the document store in the form
  the other jobs expect, and reports whether each is complete (a spec has the problem, the
  solution, the decisions and what is out of scope). The owner's own files are not changed.
- With a plan and a spec: the grilling and the first approval are skipped; the writer writes
  only the tickets and the owner approves them. With a plan only: the grilling and the first
  approval are skipped; the writer writes the spec and the tickets. With a spec only: a plan
  is written from the spec without a grilling, so that later change requests have one.
- A document the scout reports as incomplete is not refused: its gaps become the first
  grilling round, and the flow goes on from there.
- Other sources on the form are still read, and where they contradict the documents the
  contradiction is asked as a question.

### When the documents are behind the code

- **The code wins.** A plan and a spec say what was meant; the code is what exists. Roci never
  writes a ticket to bring the code back to an older document.
- **When the check runs.** Before any ticket list is written or rewritten: at a start, also one
  from existing documents; at every change request; when a finished feature is reopened. It
  compares the plan and the spec with the feature's repo on its default branch.
- **Who runs it.** The scout lists the differences and where each is. The job that decides
  (the planner or writer at a start, the replan job at a change request) sorts them into the
  three kinds, since "built differently" is a judgement.
- **The three kinds.** Each difference is one of: already built; built
  differently; no longer possible as written.
- **What happens to each.** Already built: the documents are brought up to date and no ticket
  is written for it. No longer possible: the documents are brought up to date and the reason
  is noted. Built differently: this may be a decision or a mistake, so it is asked as a
  question in the grilling (the first round at a start, the one round of a change request),
  with "the code is right" as the recommended answer.
- **Where it shows.** The documents in Roci's store are rewritten to match; the owner's own
  files are not. The approval card lists the differences found and how each was settled, next
  to the ticket list. With nothing found, the card says so in one line.
- No extra stop is added: the check uses the grilling round and the approval card that exist.

### Roles, models and tokens

The pack names no model. Each role has an optional model in the pack's config, passed to the
agent through the model flag its agent definition already has; a role without one runs on
the agent's default. The guide gives the tiers below as advice.

| Role | Work | Tier advised |
| --- | --- | --- |
| Scout | Reads the sources and the repo; reports findings | Cheap |
| Griller, planner, writer, replan | Decide from the scout's report | Strong |
| Dev | Builds one ticket | The home's usual dev model |
| Reviewer | Reads one diff against one ticket | Strong |

Four rules:

1. **Scan once, reuse.** The scout's report is a file in the feature's namespace of the
   document store: what each source says, the parts of the repo the feature touches, the
   differences between documents and code, and what it could not or did not read. Later jobs
   read the report, not the sources and the repo.
2. **Scan only what changed.** The report records the commit it was made at. At a change
   request or a reopening, the scout looks at what changed in the repo since that commit and
   at any new source the request names, and updates the report.
3. **Deciders do not explore.** The griller, planner, writer and replan jobs are given the
   report and the documents. They may open a file the report names; they do not search the
   repo or open the sources. A decider that lacks a fact asks for a scout run with a named
   question, at most once per step, and does not look itself.
4. **The scout reports, it does not judge.** It lists facts and where they are. Sorting
   differences into kinds, sizing tickets and every recommendation belong to a decider.

Limits and checks:

- The report's list of what was not read is shown on the approval card, so a gap left by a
  cheap scout is visible before the owner approves.
- The dev job does explore: it works in the code. It gets its ticket, the spec and the report,
  not the sources.
- Roci's quota ledger already records usage by worker; the board's page of a finished feature
  shows the usage per role from it. No savings figure is promised.

### Compatibility

Everything above is an addition: a new pack, optional keys on the intake entry and on an ask,
an optional field on one event kind, an optional Jira effect, optional config keys. No stored
event changes its meaning, no key or route is renamed.

## Testing Decisions

A good test here checks what an owner or a pack can see (events stored, cards asked, effects
requested, what the board draws), not how the engine gets there.

- **The flow of the pack: one seam, the pack's scenario tests.** The built-in packs already
  have a folder of JSON scenarios run through the simulator with jobs and answers scripted
  (`packs/jira/tests`, `packs/core/tests`). The feature pack gets scenarios for: a feature
  through to done; a source that fails; the round cap; change at each approval; a failed
  ticket and each of its four answers; a pull request closed without a merge; a change
  request in each ticket state, with and without its one grilling round, and on a finished
  feature; a start from a plan and a spec, from a plan only, from a spec only and from an
  incomplete spec; documents behind the code, with each of the three kinds of difference, at
  a start, at a change request and at a reopening; a decider asking for one more scout run;
  a second scan that covers only what changed; two features in one repo; with and without Jira; each Jira
  parent type.
- **The form and the several-part ask in the engine and the store:** the existing engine and
  store test folders, including a test that a database written before the change folds the
  same way.
- **The board:** the existing browser tests of the board, for the start form and the round
  form. The Telegram message: the existing Telegram tests.
- **The pull request trigger:** a unit test with the command line faked, as the Jira adapter's
  tests fake Jira.
- **An outside builder:** scenarios with a stand-in build workflow named in the config: the
  pack's dev and review jobs do not run; one goal per ticket gets the mapped inputs; done,
  parked and dropped are each followed; the merge is waited on after delivery. With a
  builder that reads Jira: no ticket carries the marker before its turn, each gets it at its
  turn, and the form refuses a feature without a Jira ticket.
- **Phase 2:** scenarios for a resume of each kind, the round limit, the spend limit, each
  reminder, the turn question and its no-answer case, and the end check with and without gaps.
- **The whole thing once:** one rehearsal test with the fake agent, from the form to a
  finished feature, with a fake code host.
- `tests/test_generic.py` must pass, and each home's pack suites, as the compatibility rule
  asks.

## Out of Scope

- Adapters in Roci for Figma, Slack or Notion.
- A feature across more than one repo.
- Building two tickets of one feature at once, or stacked pull requests.
- Roci merging a pull request, or moving a Jira status.
- Reading ticket state back from Jira: the local files are the truth.
- Moving this repo's own tickets out of `.scratch/`.
- Continuing a feature on another machine.
- A change request applied without the owner's approval, however small.
- Reopening a feature that was dropped or stopped.
- Writing changes back to the owner's own plan and spec files.

## Further Notes

- The built-in pack states the method in its prompts. The owner's home sets the skills list to
  its grilling, spec and ticket skills; the ticket-size rule here wins over a skill's own.
- The Jira create effect is a dry run until a home lists it as live; the scenarios cover both.
- Six tickets follow, in `issues/`, each one pull request, in blocking order. They are phase
  1: a feature from the form to its last merge. Ticket 07 is phase 2, by the pack's own rule
  that work which does not fit the cap becomes a phase and not smaller tickets.
- The pack makes the plan and the tickets; a home's harness, if it has one, builds them. A
  harness with a planning pipeline of its own is not called for planning.
- A home that names its own builder provides that workflow in its own pack; that is the
  home's work and no ticket here. A builder that still reads another tracker than Jira has
  to be moved to Jira first; that is work in the builder's own repo.
