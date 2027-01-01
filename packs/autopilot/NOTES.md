# The pack `autopilot`

It has Autopilot build a ticket, follows the ticket until it is delivered, and carries your answers. Autopilot is a separate tool
with its own repo. This pack uses three of its commands, `start`, `status --json` and `answer`, and opens none of its files.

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
- Without `autopilot.gate` a stop at a Diagnosis gate is not sent, and you are told so.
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

## What a card says

From Autopilot 0.7.109 on, its status says more than one line, and the pack shows it. Each of these fields is optional: an older
Autopilot works too, with plainer cards.

- **What happened** is `happened`, and not the `detail`, which at a Retry cap ends in the last line of the log.
- **What the tap does** stands behind the button: `means` of Autopilot's question.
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

## The stop at a gate

At each poll the trigger looks at every Diagnosis gate that waits. It makes one event when a goal `autopilot-investigate` had Autopilot
investigate the ticket, the goal above it is done or dropped, and that one has no goal `autopilot-fix`. The key holds the gate's mark, so
each gate has one event. The row `abandoned` makes a goal of it, and the effect looks once more right before the command whether a fix
came after all. A parked parent waits. A run that you started yourself, or a ticket you also asked Roci to build, is never stopped. You
hear of it only when Autopilot does not take the stop.

Those two goal kinds are not in this pack yet, so without another pack that has them nothing is ever stopped.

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
  where the old one was (it reads the cursor `trigger:harness:autopilot` when it has none of its own), so nothing is told again.
- The name `harness` stays on the old goals. So `roci pause harness` holds those goals, and the trigger looks at a pause of either
  name; `roci pause autopilot` does not hold the taps of an old goal.
- An event that waited for a goal at the moment of the swap, as during a pause, is let go without a message. Swap when nothing is paused.
- The workflow `harness-build` of such a home is not here. A goal of it that stands at `asking` or `following` still hears of its ticket,
  when a pack of the home has that workflow with its hooks.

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

The simulator runs no trigger, effect or `on_event` row, so those are in `tests/autopilot`, on the core's real parts with a stand-in for
Autopilot (`standin.py`). `test_restarts.py` takes about four minutes: it lets the core die at every point where it can.
