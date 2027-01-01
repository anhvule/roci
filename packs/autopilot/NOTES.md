# The pack `autopilot`

It has Autopilot build a ticket, follows the ticket until it is delivered, and carries your answers. Autopilot is a separate tool
with its own repo. This pack uses three of its commands, `start`, `status --json` and `answer`. It opens none of its files but the
`result.json` of an investigation, which the status names.

It can also be the investigator and the fixer of the pack `bug`: see "Bugs".

## Switching it on

1. List the pack and say where Autopilot is. There is no default for the path.

   ```toml
   [packs]
   paths = ["../core/packs/core", "../core/packs/autopilot"]

   [pack.autopilot]
   autopilot = "/path/to/autopilot.py"

   [effects]
   live = ["telegram.send", "autopilot.start", "autopilot.answer", "autopilot.look", "autopilot.gate"]
   ```
2. `python3 /path/to/autopilot.py status --json` must print one JSON object. Use the Python that Roci runs on, because the pack does too.
3. `roci doctor`. Its line `pack autopilot` says what is wrong with the path.
4. Restart Roci, from a terminal of your own and not from an agent session (see "Started from an agent session").

- Without `autopilot.start` in `live` nothing is asked: the goal parks, and its reason names the line to change.
- Without `autopilot.look` only the button "I ran it, look again" is slower: the next poll does it.
- Without `autopilot.gate` a stop at a Diagnosis gate is not sent, and you are told so. `autopilot.investigate` is only for bugs.
- `[pack.harness]` is read too, from the time when a home had this pack as its own. A key that is in both counts from `[pack.autopilot]`.

To ask for a ticket, start a goal of the kind `autopilot-ticket` with `inputs.ticket`, such as `APP-7`.

## How it works

- `workflows/autopilot-ticket.toml` is one ticket. A goal starts at `run` with a job of the placeholder worker `autopilot`, which no runner
  takes, and the hook `hand_over` moves it on in the same round. When you asked for the ticket it goes to `asking`, which runs
  `autopilot start`, and then to `following`, which waits with no time limit.
- **A ticket that no goal follows** gets a goal of the same kind when something happens to it: Autopilot picked it up by itself, or its PR
  went red after its goal had ended. Such a goal has `inputs.picked_up`, goes straight to `following`, and never runs `start`.
- `adapters/autopilot.py`: the trigger runs `autopilot status --json` every 30 seconds and makes one event of each change.
- `workflows/autopilot-note.toml`: a message about Autopilot itself (missing, too old, unreadable, or answers refused).
- `workflows/autopilot-stop.toml`: a bug investigation is over and nobody was asked to fix the bug, so it says `stop` at the Diagnosis gate
  where Autopilot's run still waits. See "The stop at a gate".
- `workflows/autopilot-investigate.toml` and `workflows/autopilot-fix.toml`: see "Bugs".

## What a card says

From Autopilot 0.7.109 on, its status says more than one line, and the pack shows it. Each of these fields is optional: an older
Autopilot works too, with plainer cards.

- **What happened** is `happened`, and not the `detail`, which at a Retry cap ends in the last line of the log.
- **What the tap does** stands behind the button: `means` of Autopilot's question.
- **Two buttons at a token cap** (`questions`, from Autopilot 0.7.116 on): a run that reached its run cap for tokens can be cleared, or given
  half as much again. Each button says what it does, and your tap gives Autopilot the mark of that button. Autopilot takes the second once
  for a run, so at the next stop the card has one button and names `autopilot extend`. When the second comes or goes while the card is open,
  a new card takes its place.
- **`command`** is on the card, with the repo it runs in, to be copied as it is. One that the core would not show to the letter (longer than
  300 characters, or with a backtick or an invisible character) is not shown; the card then says where to read it.
- **Only a command can answer** (a `command` and no `question`): the card is a question with the one button "I ran it, look again". So the
  goal is `waiting_you`, and `now` lists it. The tap answers nothing at Autopilot. It requests the effect `autopilot.look`, which reads the
  status once. When the wait is still there, the card comes again and says so. In any case the trigger tells the ticket's state again at its
  next poll, so nothing is lost when the look failed or is not in `live`.
- **A question that takes more than a tap** (`blocking_question`, from Autopilot 0.7.107 on) has one button for each of its choices, in
  Autopilot's order and with its number. Behind a button stands what follows, or that it is your own earlier answer and where you said it.
  Your tap gives Autopilot the number, and your reply to the card gives it your words, as you wrote them but on one line. A question without
  choices has no button. A card has at most 6 buttons: further choices are listed, and a reply with the words of one takes it.
- **The Forward-port** ("Nothing to port", "Bring it to main") is such a question, but words alone do not say which. A reply there brings the
  card again with your words on it, and they go along with the button you then tap.
- **A card closes itself** when the status no longer has that wait, and when a Verifier works on it.
- **`verifying`**: one quiet line for each Verification, "T is being verified", and the goal's fact `verifying` for as long as it runs.
- **The Day ceiling** brings no message of this pack, because Autopilot tells you itself when the day reaches it. When you ask for a ticket on
  such a day, Autopilot takes it all the same, and the quiet message that it was taken says that the day is over its ceiling.
- What a run has used, its run cap (`cap`), the warning before it (`warned`) and the numbers of the day (`day`) are on no card: they ask
  nothing of you. `autopilot status` shows the use of each run and of the day.
- After a Verification that you started, Autopilot keeps the words of its last pass until the next one, also when it passed. So the same
  words bring no card for 10 minutes. Other words do at once.

## When no loop runs

A request (`autopilot start`) is only taken up by a looping `autopilot run`. From Autopilot 0.7.109 on, the status says of each request
whether it waits for one (`waits_for_loop`):

- **No loop runs:** one message, aloud, "T waits, and no Autopilot loop runs". It has the command that starts one, with the path from the
  config, because nothing installs the word `autopilot`. The quiet "T waits at Autopilot" right after `start` stays.
- **Once for each goal**, also over a restart or a resume. The goal's fact `no_loop` holds that it was told. It is told again only
  after the status showed a loop, or the request was taken up, and then waits for a loop again.
- **A loop starts, or the request is taken up:** one quiet line, "T waits for no loop any more". When something else still holds the
  request, as a full cap, the line says so. A request that ends at once (refused, delivered) gets only the message of that end.
- An older Autopilot says nothing of a loop, so there is only the quiet line after `start`.

## After an answer

Autopilot drops the question from its status as soon as it is answered, by a tap here or in a terminal. The ticket stays
`blocked`, in the same words, until Autopilot's next pass (every 300 seconds, and later when a pass is long or nothing loops). A
ticket that is blocked with no button looks exactly the same. Only time tells them apart:

- When a run waits for you ("needs you: …") and there is no question and no command, the pack says nothing for 10 minutes. An
  answered ticket has gone on by then. The clock starts again at every change of the ticket.
- After that it says once, aloud, "T is still blocked". The message fits both cases: if you answered, look whether
  `autopilot run` is looping; if not, here are the terminal commands.
- The cost: a run that waits with no button is told 10 minutes late. Red checks, a conflict or a lost window are told at once,
  because Autopilot only says those in a pass.
- After a tap, the card says "answered" at once, before Autopilot has heard of it. So a quiet line follows when it was
  taken: "Your answer to T went through".

## Bugs: the investigator and the fixer of the pack `bug`

Two goal kinds, for "Your own investigator" and "Fix it" in `BUILD-WORKFLOWS.md`, section 9:

- `autopilot-investigate` makes a small ticket in Jira after your tap, assigns it to you, runs `autopilot start <T> --investigate
  --evidence <folder>`, waits until the run stands at its Diagnosis gate, and ends with Autopilot's `result.json` as the data of its last
  job. The run stays at the gate.
- `autopilot-fix` is "Fix it" on the card. It says `go` at that gate and follows the ticket to its draft PR, as `autopilot-ticket` does.

When the bug investigation is over without "Fix it", `autopilot-stop` says `stop` at that gate ("The stop at a gate").

**The evidence** is a folder that is new for each start and is removed after it, because Autopilot copies it: `diagnosis.md` as the pack
`bug` wrote it, and `request.md` with the release and its tag, the good tag for `--reproduction --good`, and what counts as reproduced. The
diagnosis is never in Jira.

**The assignment.** The step `assigning` requests `jira.update` with the ticket and the assignee `me`, the account of the token of
`[pack.jira]`. It needs no second tap, because the pack `jira` lets a workflow ask for none (`may_skip_tap`) and you have just allowed the
ticket. Autopilot is asked only after it went through. When it does not, the goal parks there, and a resume tries only the assignment
again: it makes no second ticket.

**The result.** `adapters/result.py` is the script of the worker `autopilot-result`. It reads the `result.json` that the status names and
passes on `verdict`, `reproduction`, `control`, `control_reason`, `suspect`, `tried`, `evidence` and `notes`, as Autopilot wrote them.
Whether they fit is for the pack `bug` to say.

**"Try again".** The pack `bug` can resume a parked investigator that does not stand at `end.parked`. This one never does: it parks at
`ticket`, `assigning`, `asking` or `following`, also when the result was not taken or its job was lost. So "Try again" goes on with the
same goal and the same ticket. Only a goal whose ticket you declined is dropped, and then a new one is right.

**How the fix finds its ticket.** The effect `autopilot.gate` takes the newest investigation under the same parent that Autopilot
accepted. A hook cannot do that: it sees no goals beside its own.

### Switching it on

1. The pack `jira` has to be there and able to make tickets (`BUILD-WORKFLOWS.md`, section 6). Without it a goal parks and says so, and
   `roci doctor` fails as soon as a table of step 3 is there. The rest of this pack needs no Jira.
2. Name both kinds in the config of the pack `bug`:

   ```toml
   [pack.bug.investigator]
   kind = "autopilot-investigate"

   [pack.bug.investigator.inputs]
   repo = "{repo}"
   release = "{release}"
   tag = "{tag}"
   good_release = "{good_release}"
   good_tag = "{good_tag}"
   diagnosis = "{diagnosis}"
   observation = "{observation}"
   investigation = "{goal}"

   [pack.bug.fixer]
   kind = "autopilot-fix"

   [pack.bug.fixer.inputs]
   diagnosis = "{diagnosis}"
   result = "{result}"
   repo = "{repo}"
   release = "{release}"
   issue = "{issue}"
   ```
3. Add one table for each repo ("The tables for bugs").
4. Add `autopilot.investigate`, `autopilot.gate`, `jira.create` and `jira.update` to `live` under `[effects]`, and restart Roci.

### The tables for bugs

```toml
[pack.autopilot.investigate.my-app]     # the `name` of the repo under [[pack.bug.repos]]
project = "APP"                         # the key of the Jira project
type = "Bug"                            # optional, default `issue_type` of [pack.jira]
labels = []                             # optional
autopilot_repo = "my-app"               # optional: the repo's name in Autopilot's config, default the name above
reality = { "The app's entry point" = "src/main.py:1" }
```

`reality` is the ticket's `## Repo reality` table. Each `<path>:<line>` must be there at the base branch, or Autopilot refuses the
ticket. Name files that stay. `MISSING — prerequisite: APP-1` is allowed too. A repo without a table parks the goal, and the reason names
the table to add.

The tables are read under `[pack.harness.investigate.<repo>]` too. But `investigate` is one key: when both names have one, only the tables
under `[pack.autopilot]` count.

### What Autopilot asks of the ticket

| Check | How the ticket meets it |
|---|---|
| assigned to you | `jira.create` sets no assignee, so the step `assigning` does it. The Jira account in `[pack.jira]` must be the `owner` of Autopilot's config, else the goal parks with "not-assigned-to-owner". |
| not closed, and in a state it picks up | As the project's workflow makes a new issue. |
| `- agent: ready` in the last "Owner's notes" | Always in the text. You see it before your tap. |
| `- kind: investigate` in the same notes | Always in the text. With it Autopilot's loop starts no ordinary build on the ticket; it waits for our `start --investigate`. Needs Autopilot 0.7.100 or newer. |
| the last edit is yours | Creating it is the first edit. The same account counts. |
| `## Repo reality` | From `reality`. |
| a repo it knows, with a folder | `- repo: <autopilot_repo>`. |
| no open blocker | A new issue has none. |

### Limits for bugs

- An Autopilot before 0.7.100 does not know `- kind: investigate`: its loop may take the ready ticket as an ordinary build before
  `start --investigate` comes. Then the goal parks, and that build goes on. So update Autopilot first. The same happens when you take the
  line out of the ticket yourself.
- `diagnosis.md` may cite documents of the pack `bug`. They are not in the evidence folder; `request.md` says so.
- "Ask the investigator again" makes a second ticket. The first run stays at its gate, silent, until the bug investigation ends. With
  "Fix it" only the newest gets the go, and the older one is never stopped: stop it yourself.
- Once there is a goal `autopilot-fix`, no stop is sent, also when that goal is parked or dropped. The run then stays at its gate.
- The go is for the gate as it stands when you tap "Fix it". When the Diagnosis changed since the card, it is for the new one.
- When the go or the stop came to Autopilot but Roci died before it knew, it is given again and is "too late". A fix then parks, and a
  resume only follows the ticket.
- When you answer the gate yourself in a terminal before Roci has read it, the goal waits until the ticket is delivered.
- A bug investigation that you drop while the ticket's tap waits leaves that tap open. If you allow it, the ticket is made and assigned to
  you, and the goal parks before Autopilot is asked. The ticket then waits at Autopilot for a `start --investigate`. The same goes for
  any goal that parks after the assignment, as when the diagnosis cannot be read.
- Autopilot has no run to fix when "Fix it" comes with no investigation. That goal parks and says so.

## The stop at a gate

At each poll the trigger looks at every Diagnosis gate that waits. It makes one event when a goal `autopilot-investigate` had Autopilot
investigate the ticket, the goal above it is done or dropped, and that one has no goal `autopilot-fix`. The key holds the gate's mark, so
each gate has one event. The row `abandoned` makes a goal of it, and the effect looks once more right before the command whether a fix
came after all. A parked parent waits. A run that you started yourself, or a ticket you also asked Roci to build, is never stopped. You
hear of it only when Autopilot does not take the stop.

## Started from an agent session

Autopilot takes no answer from a process that has `CLAUDECODE`, `CLAUDE_CODE_SESSION_ID` or `CLAUDE_SESSION_ID` set, because it would be
an agent's answer and not yours. When the core has one of them, the pack tells you once, before any tap. It changes nothing there.

A restart alone does not help: tmux gives a new pane the environment of its server and session, not of who asks. So take the names out
first, from a terminal of your own, with the names of your sessions (`<instance>-core`, `<instance>-runner-<machine>`):

```
for v in CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_SESSION_ID; do
  tmux set-environment -g -u $v
  tmux set-environment -t my-roci-core -r $v
done
```

Then ask for the restart (`roci restart`).

## A pause

- While this pack or everything is paused, the trigger runs nothing. Nothing is lost: what changed meanwhile follows after the resume.
- After a pause of more than a day, each open goal gets its ticket's newest state only. Tickets without a goal get no message each. If
  some are blocked, one message names them. The first poll ever does the same.
- A pause longer than 24 hours between the event and the goal of a stop loses that stop, with one message of the core.

## A store from the time when this was a home's own pack

- Its goals, questions and effects are read as they are: the kinds have the same names. An open goal goes on, and the trigger goes on
  where the old one was (it reads the cursor `trigger:harness:autopilot` when it has none of its own), so nothing is told again. "Fix it"
  finds an investigation that the old pack made.
- The name `harness` stays on the old goals. So `roci pause harness` holds those goals, and the trigger looks at a pause of either
  name; `roci pause autopilot` does not hold the taps of an old goal.
- An event that waited for a goal at the moment of the swap, as during a pause, is let go without a message. Swap when nothing is paused.
- The workflow `harness-build` of such a home is not here. A goal of it that stands at `asking` or `following` still hears of its ticket,
  when a pack of the home has that workflow with its hooks. Without one the core parks that goal at the next change of its ticket, with an
  error that the smoke check finds.

## The swap from a home's own pack

For a home that has its own copy of this pack, named `harness`. A home that changes nothing keeps working as it is. The names here are
examples: the home's small pack is `builds`, the instance config `instance/my-roci.toml`. Run the commands in the home's folder.

**Before**

1. Take the new core into `core/`, and run the home's pack suites against it, as the home's own notes say. Each must end with "N/N passed".
2. Make the small pack, when the home has the workflow `harness-build`. It is needed for the projects the home builds itself, and for each
   goal of that kind that is not over: in the old pack every ticket you asked for is one. `roci goals --state open,waiting_you,parked`
   lists them. Without such a project and such a goal, leave the small pack out. `packs/builds/` holds, copied from `packs/harness/`:
   - `workflows/harness-build.toml`, and `hooks.py` as it is;
   - the worker of the home's own project, and its scenarios. Not the workers `autopilot` and `autopilot-result`: this pack has them, and a
     name that is there twice stops the load;
   - a `pack.toml` of its own with `name = "builds"` and the `intake` of `harness-build`. No trigger, no effect and no `on_event` row.

   Its suite needs this pack beside it: `python3 core/bin/roci test packs/builds --with core/packs/core --with core/packs/autopilot`.
3. Nothing may be paused, or an event that waits is lost: `roci now` names what is.
4. Make a backup under a name of its own (`roci backup` writes one file a day, over the last one).

**The swap**

5. In the instance config, under `[packs] paths`, put `../core/packs/autopilot` in the place of `../packs/harness`, and add `../packs/builds`.
   The old pack and this one cannot be loaded together.
6. Look where the path to Autopilot is set. When only the old pack's own `pack.toml` has it, set `autopilot = "/path/to/autopilot.py"`
   under `[pack.harness]` in the instance config, because that file is no longer read. Else `[pack.harness]` stays as it is, with its tables
   `investigate`. `[effects] live` stays too, and so do the tables of the pack `bug`.
7. Restart once, at a safe moment: `roci restart --status` says whether it is one, and `roci restart` waits for it.
8. Run the smoke check: `python3 core/tests/live/instance_smoke.py --config instance/my-roci.toml`. Then `roci doctor` has the lines
   `ok   pack autopilot` and `ok   trigger:autopilot:autopilot`, and `roci goals` shows the same goals at the same steps as before.

From then on ask for a ticket with the goal kind `autopilot-ticket`. `harness-build` still works, and a script of the home that starts one
needs no change. When the last such goal is over and the home builds no project itself, take the small pack out.

**The way back**

1. In `[packs] paths`, put `../packs/harness` back in the place of `../core/packs/autopilot`, and take `../packs/builds` out. Restart.
2. Goals from before the swap go on. The old pack does not follow a goal that was made after it, so stop each of those that is not over
   (`roci stop G-12`). It stops nothing at Autopilot, and the ticket's next change makes a new goal. This lists them, with the port of
   your instance:
   `curl -s "http://127.0.0.1:7624/v1/goals?pack=autopilot&state=open,waiting_you,parked"`. When an investigation for a bug is among them,
   "Try again" on the card of its bug starts a new one.
3. What changed between the swap and the way back may be told a second time, because the old pack goes on where it stopped. A ticket that was
   delivered meanwhile can get one more goal, which ends at once.

## Limits

- A workflow has one start step and cannot branch before it, so every goal leaves one cancelled job behind.
- The board does not show that Autopilot is out of order, because the trigger itself works. You get the message only. `roci doctor` looks
  at the path and not at what Autopilot answers.
- All effects run one after another in one thread. A `start` or `answer` that hangs holds back Roci's messages for up to 45 seconds a try.
- Two goals for one ticket can be open until the next poll. Then one ends: the one you asked for stays, and of two alike the older one.
- A goal that ends `done` also gets the core's own "Result" card, so a build you asked for ends with two messages.
- When a ticket is blocked, goes on and is blocked again with the same words between two polls, and it has no question
  either time, the status looks the same. It is then not told a second time. With a question the mark differs.
- A tap in the same moment as the event that ends its goal is sent, and you are told so, but not what came of it.
- When Roci dies between the command `answer` and its record, the command runs again with the same mark. Autopilot
  then says that the question is closed. You get "Too late", which says that the answer may have gone through before.
- `roci stop` on a goal does not stop Autopilot's run. The ticket's next change makes a new goal.
- A parked goal stays parked when its ticket goes on without it. The ticket then gets a new goal.
- A ticket that Autopilot refused by itself, and that no goal asked for, is not told here. Autopilot tells it in its own way.
- Only a tap in Telegram or on the board answers, and for a `blocking_question` also your words from there. Anything else, such as
  `roci answer` on the command line, brings the card again. Words that Roci's front door takes for an answer, without a reply to the card,
  count too when it names no choice: Autopilot then gets that whole message.
- A core or pack from before the second button at a token cap reads only the first one of a card. So after a step back to one, do not tap
  the second button of a card that is still open: it would clear the wait. Answer in your terminal.
- A reply that Autopilot refuses brings the card again, but for a question of the run you write the words once more.
- A new status of Autopilot that means "over" is read as work until this pack knows it.
- When you park a goal within seconds of a tap and Autopilot then refuses that answer, nobody says so. The question stays open at
  Autopilot, and `autopilot status` shows it.
- When the loop stops while a run works, nobody is told at once: its claim is then not verified and its PR not watched until a loop runs.
- A poll that falls into the seconds of a loop's restart, while a request waits, tells that no loop runs. The quiet line follows at the
  next poll.
- The quiet lines "is being verified" and "still waits" are noted before they are sent, so a Roci that dies between the two loses them.
- A file name or version in Autopilot's own words, such as `config.toml`, holds an invisible character in Telegram, so
  that it is no link. Type it instead of copying it. The pack's own commands can be copied.

## Tests

```
python3 bin/roci test packs/autopilot --with packs/core
python3 -m unittest discover -s tests/autopilot -t .
```

The scenarios in `tests/with_jira/` need the pack `jira`, so `tests/autopilot/test_investigate.py` runs them and the first command does not.

The simulator runs no trigger, effect or `on_event` row, so those are in `tests/autopilot`, on the core's real parts with a stand-in for
Autopilot (`standin.py`) and one for Jira (`bugs.py`). `test_restarts.py` takes about four minutes: it lets the core die at every point where it can.

What Autopilot says is held by two copies of its own fixtures, in `tests/fixtures/autopilot_status/`: every key it can say, and the
oldest status this pack supports. When Autopilot adds a key, copy them again as the `README.md` there says. `test_status_fixtures.py` then
fails for each key that the pack does not read, until it does or the key is named there with the reason.

After an update of Autopilot, run the check on the real one, by hand. It is not part of the test run:

```
AUTOPILOT_PY=/path/to/autopilot/autopilot.py python3 tests/live/autopilot_contract.py
```

`AUTOPILOT_PY` must be in a checkout of Autopilot's repo. The check runs `status --json` on a made-up home and no other command, and has
Autopilot's start checks read the ticket that `autopilot-investigate` makes. It reads nothing of your own Autopilot.
