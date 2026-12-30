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
