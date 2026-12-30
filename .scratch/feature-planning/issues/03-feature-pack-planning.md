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

**Status:** ready-for-agent

- [ ] Scenario tests cover: through to approved; a source that fails; the round cap; Change at each approval; Drop; a ticket list over the cap sent back to the writer
- [ ] No plan, spec or ticket file is written inside any repo
- [ ] No ticket is written for work the repo already has; a difference of the kind "built differently" reaches the owner as a question
- [ ] The approval card lists the differences found, or says in one line that none were
- [ ] With the pack not listed, nothing of it loads
- [ ] The sources and the repo are read by the scout only; the deciders' prompts and allowed tools give them the report, the documents and named files, and no search of the repo or the sources
- [ ] A role with a model set runs on it; a role without one runs on the agent's default; an unknown role in the config fails the load with the key named
- [ ] The approval card shows what the scout did not read
- [ ] With a ticket template set, the tickets follow it; a missing template file fails the load with the key named
- [ ] A scenario with an instruction planted in a source: the report quotes it and no job acts on it
- [ ] The pack's prompts and files name no person, company, repo or skill; the skills list comes from config
- [ ] One rehearsal test with the fake agent runs from the form to the second approval
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
