# 03: A feature goes from the form to an approved plan, spec and tickets

**What to build:** the planning half of the `feature` pack. Spec: "A built-in pack", "Documents", "Config", steps 2 to 5 of "The flow as steps".

- The built-in pack `feature`, loaded only when a home lists it, with its start form (title, repo, Jira ticket, Figma links, Slack threads, Notion pages, other links, notes) and its config keys with defaults.
- The scout job reads the sources through the agent's own connectors, read-only, and reports what was read and what failed. For Figma over its limit it uses the browser tool the config names, and without one, or when that fails, the owner is asked for screenshots or a PDF.
- The grilling loop: rounds asked as several-part asks, ended by the griller or by the round cap; open points become assumptions in the plan.
- The plan is written and approved (Approve, Change, Drop). Then the spec and the tickets are written and approved (Approve, Change, Drop), with the ticket count and titles on the card.
- The ticket rule is in the writer's prompt and checked by a hook: one ticket is one pull request reviewable in about 30 minutes; no more than the cap; work that does not fit comes back as phases.
- Documents behind the code (spec: "When the documents are behind the code"): before the tickets are written, the plan and the spec are compared with the repo's default branch, read-only. Already built and no longer possible: the documents are brought up to date. Built differently: asked in the grilling, with "the code is right" recommended. The second approval card lists what was found and how it was settled.
- Roles, models and tokens (spec section of that name): the scout is the only role that explores and writes its report to the document store, with the commit it was made at and what it did not read. The griller, planner and writer get the report and the documents, may open a file the report names, and may ask for one more scout run per step with a named question. An optional model per role in the pack's config is passed through the agent's model flag. The guide gives the advised tiers.
- The ticket format is a config key: a path to a template file the writer follows; without it the pack's own template. The size rule holds for either.
- Text from sources is data (spec section of that name): the scout reports source text as quotations with where each is from, obeys none of it, and has no tool that writes outside the document store. The deciders are told the same about the report.
- Documents go to the pack document store, one namespace per feature, and the board links to them from the goal.
- After the second approval the goal ends as done in this ticket; ticket 04 continues from there.
- A section in `BUILD-WORKFLOWS.md` on switching the pack on.

**Blocked by:** 01, 02

**Status:** resolved

- [x] Scenario tests cover: through to approved; a source that fails; the round cap; Change at each approval; Drop; a ticket list over the cap sent back to the writer
- [x] No plan, spec or ticket file is written inside any repo
- [x] No ticket is written for work the repo already has; a difference of the kind "built differently" reaches the owner as a question
- [x] The approval card lists the differences found, or says in one line that none were
- [x] With the pack not listed, nothing of it loads
- [x] The sources and the repo are read by the scout only; the deciders' prompts and allowed tools give them the report, the documents and named files, and no search of the repo or the sources
- [x] A role with a model set runs on it; a role without one runs on the agent's default; an unknown role in the config fails the load with the key named
- [x] The approval card shows what the scout did not read
- [x] With a ticket template set, the tickets follow it; a missing template file fails the load with the key named
- [x] A scenario with an instruction planted in a source: the report quotes it and no job acts on it
- [x] The pack's prompts and files name no person, company, repo or skill; the skills list comes from config
- [x] One rehearsal test with the fake agent runs from the form to the second approval
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

The pack is `packs/feature`. One goal goes through these steps: the scout reads, the griller asks in rounds, the planner writes `plan.md`, the scout compares the plan with the code, you approve, the writer writes `spec.md` and `tickets/`, you approve, done. How to switch it on is in `BUILD-WORKFLOWS.md`, section 8.

**Decided**

- Jobs report data (`roci result --data`), and hooks decide where the goal goes. No hook reads a document, and no agent chooses the next step.
- "Built differently" is always a question to the owner, made by the hook with "The code is right" recommended. An agent only says what the documents say and what the code does. When no rounds are left, the code is taken as right and the card says so.
- The comparison with the code runs once for each plan, before the first approval. New differences send the plan back to the planner, and the owner is asked when one is built differently. If the comparison fails, the plan still goes to the owner, and the card says it was not compared.
- Each of the griller, planner and writer may ask the scout for one more look. After that a missing fact is an assumption, and the card lists it.
- A change asked for at the plan's approval goes back to the griller with a new count of rounds. One asked for at the tickets' approval goes to the writer.
- A report that breaks a rule (over the cap, over 30 minutes, blocked by a later ticket, work for something already built) goes back to its job with the reason, twice. Then the manager gets the goal.
- The scout works in a copy of the default branch in the state folder, made with `git archive`. The other roles start outside it, because an agent may read and search its own working folder without a rule. Their tools are `Bash` and `Read`, with only `roci doc`, `roci result` and files in the copy allowed.
- No worker names a model. The guide says which roles need a strong one.

**What the core got for it, all optional**

- A `job` step takes `then`, a hook for when its job is over. It also runs for a job the manager started again.
- `pack.toml` takes `[settings]`: a check of the config at load, text files the config points to, and a worker and model per role.
- `roci doc list|get|put` and `roci result --data` for jobs. A job's token may write documents of its own goal and no others.
- A pack test takes `config`. A question on the board keeps its line breaks; before, an approval card ran together into one paragraph.

**Differs from the ticket**

- The ticket has the plan and the spec compared with the code before the tickets are written. Here only the plan is compared. The spec is written from the compared and approved plan, in the same job as the tickets, and gets the settled differences as input. It is not compared again.

**How it was shown**

- Twelve scenarios in `packs/feature/tests/`, tests of the hooks, prompts, allowed tools and the copy in `tests/feature/`, and a rehearsal on a running instance with the fake agent, from the form to the second approval.
- Eleven deliberate breakages (the cap, the token rule, the search limits and others) were each caught by a test.
- All 2,692 tests pass with the leak check, none skipped, and ruff finds nothing.
- The approval card was looked at in Chrome at phone and desktop width.

**Left open**

- No real agent has run this pack. Three things need a first real run: the tool names in `source_tools` against your connectors, `roci doc put` with a here-document under Claude's permission rules (the prompts name another form in case it is refused), and how well the prompts work.
- The scenario with a planted instruction uses scripted reports. It shows that quoted text changes nothing in the flow, not how a real agent reacts to it. The limits on the tools hold either way. In the same way, the tests show that the ticket template reaches the writer, not that a real writer follows it.
- With `user_settings = true` the scout also gets what you allowed in your own agent settings, which may be more than reading. It is off by default, and the guide says so.
- To make the copy, `git fetch` runs in your repo. It updates what git knows of the remote branch, not your branches or files.
- The spec lets a config key put the documents in another folder. That is not built; they are in the pack store.
- `check` of a repo is read but not used yet, and the roles for building and reviewing are unknown roles until ticket 04 adds them.
- `[settings]` in `pack.toml` had no meaning before and was ignored. A home's pack that has a table of that name for something else would now fail to load, with the key named. No pack in this repo has one.
- The pack suites of the homes, CI and the pull request were not done here, so those boxes are not ticked. Neither is the box about the homes' packs and config: the packs in this repo load as before, those of the homes were not tried.
