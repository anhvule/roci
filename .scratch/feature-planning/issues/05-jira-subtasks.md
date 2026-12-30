# 05: The tickets are created in Jira under the ticket the owner sent

**What to build:** the second approval offers "Approve and create in Jira" when the feature started from a Jira ticket. Spec: "Jira".

- The scout job reports the Jira ticket's issue type. Story or Task: subtasks. Epic: child issues. Subtask: the owner is asked for another ticket key before the approval card.
- One request of the existing create effect for the whole batch, in blocking order, waiting for one tap. Each issue's text is its ticket file; blocking edges are named in the text.
- The keys are written into the ticket files and the goal's facts. With keys present, the dev job of ticket 04 puts the key in the pull request title (a small change there if 04 has landed, else an input 04 reads).
- Without a Jira ticket the button is absent. A declined tap goes on with local tickets only. A failed create parks the goal with the reason; a retry does not create an issue twice.
- Publishing tickets (spec section of that name): each ticket file records the key it got. With the config key that says the builder reads Jira, the start form requires the Jira ticket and the second approval's one way on is "Approve and create in Jira". Tickets are created without the ready marker; ticket 04 writes it at each ticket's turn. A ticket's headings survive: read back from Jira, the text has the same headings as the file.
- The Jira pack gains an optional update effect beside create and comment: it changes an issue's description and assignee. Its policy is a tap by default; a workflow may ask for none where the owner's approval came before (the marker in ticket 04). It is a dry run until listed as live.

**Blocked by:** 03

**Status:** resolved

- [x] Scenario tests cover: each parent type; no Jira ticket; a declined tap; a failed create and a retry without doubles; the effect not live (dry run)
- [x] The Jira adapter's tests cover the update effect with Jira faked
- [x] The existing create and comment effects and their payloads are unchanged
- [x] With a builder that reads Jira: a feature without a Jira ticket is refused at the form; no created issue carries the ready marker
- [x] A ticket created and read back has the same headings
- [x] Roci moves no Jira status and deletes no issue
- [ ] Nothing is renamed or removed; a home's existing packs and config load unchanged
- [ ] What CI runs passes: the leak-checked tests and the lint
- [ ] `tests/test_generic.py` passes and each home's pack suites pass
- [x] A dated line in `CHANGELOG.md`
- [ ] Lands as its own branch and pull request

## Answer

With the Jira pack listed and a Jira ticket on the form, the second approval also offers "Approve and create in Jira". One tap then creates all tickets under that ticket, and each ticket file gets the key of its issue.

**Decided**

- The scout reports the issue type and Jira's own level for it. Level 0 (story, task) gives subtasks, level 1 (epic) child issues. For a subtask, a ticket above an epic, or one that could not be read, the owner is asked for another key; the scout looks at that one, and the owner may also go on without Jira.
- The second approval is one of three steps: without Jira, with the choice, and for a builder that reads Jira. An ask step has fixed options, so three steps needed no change to the core.
- A script job, not an agent, reads the ticket files, and another writes the keys into them. Hooks still read no document. The key is one line, `**Jira:** ABC-12`, under the file's title. The ticket list in the facts has it as `jira`, which is what ticket 04 reads.
- An issue's title starts with the ticket's number ("02: List a basket"), so that "Blocked by: 01" in the text means something in Jira. If a file does not name what blocks it, a line is added in Jira.
- The text is sent with `format = "markdown"`, which gives real headings, lists, code and bold. Other packs' creates are sent as before.
- A failed create parks the goal. What was created is kept, and a second try requests only the rest. For the one it is not sure of (a timeout), the effect first looks under the parent for an issue with that title.
- The ready marker is taken out of every text that is created, wherever it stands, also when it came from a quoted source.
- `jira.update` changes the description, the assignee or both. A hook can ask for it without a tap (`policy = "auto"`), because its pack says `may_skip_tap`; no other kind in this repo does.

**New keys**

- `[pack.feature]`: `subtask_type` ("Sub-task"; some Jira projects call it "Subtask"), `builder_reads_jira`, `ready_marker`.
- Core, all optional: `required_from` on a form field, `may_skip_tap` on an effect, a `result` on a failed effect, `packs` in a pack test.

**Where the ticket left something open**

- With a builder that reads Jira, a declined tap goes back to the approval, not on with local tickets: such a builder could not see them. A dry run parks the goal for the same reason.
- That builder needs the Jira pack. Without it the goal parks at its start and says so.
- The board requires the Jira ticket. A goal started another way (command line, chat) is not checked by the form, so the workflow asks for the ticket before the second approval.

**For ticket 04**

- `RequestEffect(kind="jira.update", policy="auto", payload={"ticket": key, "description": text + marker, "format": "markdown", "assignee": "me"})`. The description replaces the old one, so it must be the whole text. The step `texts` shows how to get it from the file.
- The pull request title takes its key from `tickets[].jira`.

**How it was shown**

- Nine new scenarios, tests of the hooks and of the script against a real server, tests of the Jira adapter with Jira faked, and a rehearsal that goes through the approval, the tap and a dry run on a running instance.
- All 2,751 tests pass with the leak check, none skipped, and ruff finds nothing.
- Fourteen deliberate breakages: thirteen were caught by a test, and the fourteenth showed a condition that was not needed, which is gone.

**Left open**

- Nothing was sent to a real Jira. A first real run should check the name of the subtask type, that Jira takes the converted text, and what a tool that reads the issue back makes of it. The test for the headings converts back with its own code.
- After a timeout under an epic, the look for an existing issue uses Jira's search, which can be some seconds behind. A second try right after the first could miss the issue and create it twice. Under a story or task the subtasks come from the ticket itself, without that delay.
- Resuming a parked goal goes through the manager agent, as for every workflow. It may go back to `texts`; it is not forced to.
- If tickets are rewritten after some were created, an issue whose ticket got another title stays in Jira as it is. Ticket 06 is about such changes.
- Tables and quotes in a ticket stay plain text in Jira.
- The pack suites of the homes, CI and the pull request were not done here, so those boxes are not ticked. Neither is the box about the homes' packs and config: the packs in this repo load as before, those of the homes were not tried.
