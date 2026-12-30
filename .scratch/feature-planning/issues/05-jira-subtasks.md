# 05: The tickets are created in Jira under the ticket the owner sent

**What to build:** the second approval offers "Approve and create in Jira" when the feature started from a Jira ticket. Spec: "Jira".

- The scout job reports the Jira ticket's issue type. Story or Task: subtasks. Epic: child issues. Subtask: the owner is asked for another ticket key before the approval card.
- One request of the existing create effect for the whole batch, in blocking order, waiting for one tap. Each issue's text is its ticket file; blocking edges are named in the text.
- The keys are written into the ticket files and the goal's facts. With keys present, the dev job of ticket 04 puts the key in the pull request title (a small change there if 04 has landed, else an input 04 reads).
- Without a Jira ticket the button is absent. A declined tap goes on with local tickets only. A failed create parks the goal with the reason; a retry does not create an issue twice.
- Publishing tickets (spec section of that name): each ticket file records the key it got. With the config key that says the builder reads Jira, the start form requires the Jira ticket and the second approval's one way on is "Approve and create in Jira". Tickets are created without the ready marker; ticket 04 writes it at each ticket's turn. A ticket's headings survive: read back from Jira, the text has the same headings as the file.
- The Jira pack gains an optional update effect beside create and comment: it changes an issue's description and assignee. Its policy is a tap by default; a workflow may ask for none where the owner's approval came before (the marker in ticket 04). It is a dry run until listed as live.

**Blocked by:** 03

**Status:** ready-for-agent

- [ ] Scenario tests cover: each parent type; no Jira ticket; a declined tap; a failed create and a retry without doubles; the effect not live (dry run)
- [ ] The Jira adapter's tests cover the update effect with Jira faked
- [ ] The existing create and comment effects and their payloads are unchanged
- [ ] With a builder that reads Jira: a feature without a Jira ticket is refused at the form; no created issue carries the ready marker
- [ ] A ticket created and read back has the same headings
- [ ] Roci moves no Jira status and deletes no issue
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [ ] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request
