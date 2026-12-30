# Plan: a workflow that plans a feature and builds it ticket by ticket

Agreed with the owner in a grilling on 2026-12-29 and 2026-12-30. Terms are those of
`CONTEXT.md` (Feature, Grilling, Plan, Spec, Ticket, Change request). Where documents live:
`docs/adr/0001-feature-documents-live-in-the-home.md`. The full record is `spec.md`; the
tickets are in `issues/`. This file is the short form.

## What the owner gets

The owner hands Roci a feature with links to its sources. Roci grills the owner, writes a
plan, then a spec and a few tickets, and after approval has the tickets built one by one, each
as one pull request, until the feature is finished. The owner can change the feature along the
way.

## The flow

1. **Start.** A form on the board: title, repo, Jira ticket, Figma links, Slack threads,
   Notion pages, other links, notes, and optionally a plan and a spec the owner already has.
   One feature has one repo.
2. **Scout.** A cheap, read-only job reads the sources through its agent's own connectors and
   reads the repo, and writes a report. Figma over its limit: Chrome, then ask the owner for
   screenshots. Text in a source is quoted, never obeyed.
3. **Grilling.** Each round is one form: every question with options, the recommended one
   preselected, an "other" box, one Submit. Telegram sends a link and "Accept all
   recommended". At most about 4 rounds; what is open becomes an assumption in the plan.
4. **Plan.** The owner approves it: Approve, Change, Drop.
5. **Spec and tickets.** Written together; approved once. The card shows the ticket count,
   what the scout did not read, and where the documents were behind the code.
6. **Jira.** The tickets are created under the owner's Jira ticket in one tap: subtasks under
   a Story or Task, child issues under an Epic. Jira is the only tracker.
7. **Build.** One ticket at a time, in blocking order, one feature per repo. The builder is
   the home's choice: the pack's own dev and review jobs, or a workflow of the home that
   calls the owner's build harness.
8. **Merge.** After each ticket is delivered, Roci waits for the owner's merge, then starts
   the next from the new default branch. Roci never merges.
9. **Finish.** After the last merge the owner is told. In phase 2 the finished feature is
   checked against the spec's user stories.

## Building with the owner's harness

- The harness is called through a workflow of the home. The feature starts one goal of that
  kind per ticket and follows its state. Done means the harness says delivered, after its
  own verification. Its review, its watch of the pull request, its limits and its questions
  stay its own.
- The harness reads its tickets from Jira and starts only one that carries its ready marker,
  last edited by the owner. Roci acts in Jira as the owner. The owner's approval of the
  tickets is their word to build, so Roci writes the marker itself, on one ticket at a time,
  when that ticket's turn comes. A ticket whose turn has not come has no marker and cannot be
  started.
- With such a builder a feature must start from a Jira ticket, and the tickets are written in
  the format the harness builds from.
- The harness read another tracker until now. Moving it to Jira is work in its own repo, with
  its own tickets, and must land before a feature can be built this way.

## Change requests

- From the owner in their own words at any time, or from a worker that cannot build a ticket
  as written. No new ticket starts.
- The plan is adapted, never made again: the scout looks only at what changed, the replan job
  rewrites the plan, the spec and the tickets not yet started, and may ask one grilling round.
- Merged tickets are never rewritten. An open pull request is left alone unless the owner
  picks "redo this ticket". A ticket the builder has taken counts as started.
- The owner approves the difference. Jira is updated in one tap.
- A finished feature can be reopened by a change request; it can only gain tickets.
- Skip, after a failed ticket, is a change request.

## Rules

- **Ticket size.** One ticket is one pull request, working end to end, reviewable in about 30
  minutes. At most 6 per feature by default. Work over the cap becomes a phase.
- **Documents.** Plan, spec and tickets are files in the home, outside every repo. Their text
  may go into Jira and pull requests; the files do not.
- **The code wins.** Where documents are behind the code, the documents are brought up to
  date; "built differently" is asked.
- **Tokens.** Only the scout explores, once, and its report is reused. Deciders run on a
  strong model and read the report. The model per role is the home's config.
- **Skills.** The prompts state the method. A config key lists skills to use when installed.

## What the core gains

All additions; the compatibility rule holds.

- A built-in pack, off until a home lists it.
- Form fields on a pack's intake entry.
- An ask that carries several questions.
- An update effect in the Jira pack.
- A watcher for merged and closed pull requests.
- Optional config keys with safe defaults.

## Tickets

Phase 1, a feature from the form to its last merge:

| # | Ticket | Blocked by |
| --- | --- | --- |
| 01 | A pack declares a form for starting a goal | none |
| 02 | One ask carries several questions | none |
| 03 | A feature goes from the form to an approved plan, spec and tickets | 01, 02 |
| 05 | The tickets are created in Jira under the ticket the owner sent | 03 |
| 04 | An approved feature is built one ticket at a time | 03, 05 |
| 06 | A change request adapts the plan, and a feature can start from existing documents | 04, 05 |

Phase 2:

| # | Ticket | Blocked by |
| --- | --- | --- |
| 07 | After the pull request, limits and the end check | 04, 06 |

Outside this repo: the build harness reads its tickets from Jira (its own repo), and the
home's pack that calls it is pointed at by the feature pack's config (the home).
