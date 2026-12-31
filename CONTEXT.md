# Roci core

The words this repo uses for the orchestrator core and the places it runs.

## Where the core runs

**Home**:
A folder that holds the core as `core/` next to one owner's own config, packs and wrappers.
_Avoid_: Install, deployment, workspace

**Instance**:
One running core and runner started from a home's config.
_Avoid_: Server, environment

**Canary home**:
A home whose `core/` is a live clone of this repo and runs `main` as it is.

**Pinned home**:
A home whose `core/` is a copy that changes only when its owner pulls a new one.

**Live instance**:
An instance an owner relies on: it sends real messages and spends real agent quota.
_Avoid_: Production, prod, the real roci

**Rehearsal instance**:
An instance started from a throwaway home with a fake agent backend, which sends nothing outside the machine and spends no quota.
_Avoid_: Test instance, staging, sandbox

## Planning a feature

**Feature**:
A piece of work too big for one change, which an owner hands over to be planned and then built.
_Avoid_: Epic, project, initiative

**Plan**:
The document a grilling ends in: the decisions an owner and an agent reached about a feature, which the spec and the tickets are written from.
_Avoid_: Proposal, roadmap, design

**Spec**:
The one document that says what a feature is: the problem, the solution, the user stories, the decisions and what is out of scope.
_Avoid_: PRD, design doc, brief

**Ticket**:
One slice of a spec that works end to end and is reviewed as one pull request.
_Avoid_: Task, issue, story, subtask

**Grilling**:
Rounds of questions an agent puts to an owner about a feature, each with a recommended answer, until nothing is left assumed.
_Avoid_: Interview, discovery, Q&A

**Change request**:
A wish to alter a feature after its plan was approved, which rewrites the plan, the spec and the tickets not yet started.
_Avoid_: Amendment, scope change, replan

**End check**:
The comparison of what was merged with the user stories of the spec, after the last ticket of a feature.
_Avoid_: Acceptance test, final review, QA

## Investigating a bug

**Bug**:
One fault of an app that users or testers met, whose cause is not yet known; a crash is one kind of bug.
_Avoid_: Issue, defect, incident, crash (for the general case)

**Release**:
A tagged version of an app that users run.
_Avoid_: Tag version, build, version

**Build**:
The exact code a bug was met on: a release, or a test build named by its number, branch or commit.
_Avoid_: Version, binary

**Investigation**:
The work on one bug, from its evidence to a diagnosis, ending in a bug report, a comment on the issue it came from, or nothing.
_Avoid_: Repro job, analysis

**Diagnosis**:
What an investigation produces: the cause, the evidence it cites, the reproduction when there is one, and one verdict.
_Avoid_: Analysis, report, findings

**Verdict**:
A diagnosis's conclusion, exactly one of: fix (the cause is in this repo), not-code, cannot-reproduce, elsewhere, or as-designed (the behaviour is intended).
_Avoid_: Result, outcome, judgement

**Reproduction**:
A check that captures a bug: it fails on the release that has the bug; one that never failed is not verified.
_Avoid_: Repro attempt, replay, recording

**Control run**:
A reproduction run on a release believed to be free of the bug, where it must pass. When that release does not have the feature the bug is in, the control run is not applicable: nothing was compared, and it counts neither as passed nor as failed.
_Avoid_: Baseline, comparison run

**Investigator**:
The goal kind of a home that reproduces a bug on a real build; without one an investigation reads and reasons only.
_Avoid_: Reproducer, runner

**Bug report**:
The tracker issue an investigation ends in, with its evidence.
_Avoid_: Ticket, crash ticket

**Release review**:
One reading of all the crashes of a release, which drops some, ranks the rest and starts an investigation for each one the owner keeps.
_Avoid_: Sweep, crash triage

**Drop rule**:
A rule that takes a bug out of a release review, with a written reason.
_Avoid_: Gate, filter, skip rule

**Band**:
One of four ranks, P1 to P4, a release review gives a bug from the share of users it affects and from whether it is new, at startup or rising.
_Avoid_: Score, severity

**Bug list**:
Many bugs handed over at once as a tester wrote them, in a file or a chat channel, with no tracker issue, which the owner turns into investigations with one tap.
_Avoid_: Batch, QA sheet, bug bash
