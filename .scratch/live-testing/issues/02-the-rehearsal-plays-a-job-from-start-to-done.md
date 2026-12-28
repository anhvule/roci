# 02: The rehearsal plays a job from start to done

**What to build:** checks 2 to 5 of `spec.md`, part 1, each as its own test on the rehearsal instance of ticket 01. The stub agent learns to follow a script file: ask a question with `roci ask`, wait for words in its terminal and write down what was typed, show a dialog that waits for a key, give a result with `roci result`.

- **A goal to done:** a goal is started, its job is leased and gets a terminal, the stub asks the owner one question, the test answers as the owner, the stub gives its result, the goal is done. The events are stored once each.
- **Words to a done job:** words sent to the done job are typed into its session once, and `session.input.typed` is stored.
- **A key press:** the stub shows a dialog, the owner's key is pressed once, and the stub saw that key.
- **A restart in the middle:** `roci restart` while the job waits for its answer. After it, the terminal is the same one, the question is asked once, the answer is typed once, the job ends done.

Rules:

- The owner's side goes through what an owner uses: the HTTP routes or the console bot, not the store.
- Waits are for a stored event or a line in the stub's record, with a time limit. No fixed sleeps.
- A test that fails prints the last events and the stub's terminal.
- The four tests together take under 60 s.

**Blocked by:** 01

**Status:** resolved

- [ ] The four tests pass 20 times in a row here and in CI
- [x] Each of five deliberate breaks of the product is caught: words typed twice, a key not pressed, `job.result` refused, a second terminal after the restart, the question asked twice
- [x] `python3 -m tests.leakcheck discover -s tests -t .` passes
- [ ] Lands as its own branch and pull request

## Answer

The rehearsal instance plays a job from start to done. `tests/rehearsal/test_job.py` has the four tests; nothing outside `tests/` and `README-dev.md` was changed. The rehearsal showed two product bugs of the tmux backend, which are not fixed here (below).

- **The stub agent** follows a script the test wrote: a JSON list of steps (`ask`, `wait`, `dialog`, `result`). It uses the real `roci ask` and `roci result`, and writes down what it did and all that was typed, one line each, in a record file and on its terminal. Its terminal passes each key at once and as it is, so a second press or a second line is not lost.
- **Two backends:** the goal to done and the restart run on the tmux backend, as the spec says. The words to a done job and the key press run on the hc backend (worker `stub-hc`), because the tmux backend takes no key presses and does not type words into a done job. `hc_tmux.py` now also plays the calls that backend and a key press make (`send`, `keys`, `read`, `ls`, `exec`, `events`), on the same private tmux server. The stub tells it whether it works, rests or waits in a dialog.
- **A goal that stays open:** a goal that is done takes no words, so the pack has a second workflow, `rehearsal-open`, that waits after its job.
- **Once means once:** each test counts the stored events and reads the stub's whole record. `runner_pass` first lets the runner make one more whole pass, so what it would do again is seen; `whole_record` types a mark straight into tmux, and what was typed before it is read before it.
- **A failure** prints the last events and every terminal, also when an assertion fails (`Home.explained`).

| Check | Result |
| --- | --- |
| The two rehearsal modules, 21 runs: 3 side by side, 7 in a row each, on Python 3.15 | all pass, 52 to 61 s a run |
| The four tests alone | 31 s |
| Words typed twice; a key not pressed; `job.result` refused; a second terminal after the restart; the question asked twice | each is caught |
| Also: a key pressed twice; the answer typed again after the restart | each is caught |
| No tmux | 13 tests skip with the reason, 4 pass |
| The whole suite under `tests.leakcheck`, in parts | 2,329 tests: 2 expected failures, 6 skipped (`tests/e2e`, as before), the rest pass |

Two bugs of the tmux backend, each with a test marked as an expected failure (`TmuxDeliveryTest`). There the runner types waiting words only after the agent reported through the CLI once more.

- **Words sent before the answer hold it back (ro-6rc).** A job asks, the owner sends it words and then answers. The runner looks only at the first waiting item: the words wait for a report, and the agent reports nothing because it waits for the answer. The answer is never typed, the job shows as running, and nobody is told.
- **Words to a done job are never typed (ro-msa).** The reply says "I will type this into the open agent session ... when it is at rest", but the agent of a done job has nothing more to report. The words stay in the inbox and nobody is told.

A trial fix of both, in a copy, turned both tests green; it is not in this branch. When a bug is fixed, its test fails as an unexpected success until the mark is taken off.

Left open:

- The two bugs above.
- Not run on Linux, in CI or on Python 3.11 and 3.13. The first box waits for CI.
- `hc_tmux.py` is not `hc`: a terminal's status is what the stub says, and its change feed is silent, so the runner works on its tick here.
- The key press goes in at once, as for a terminal on the core's own machine. The way through the runner, for a job on another machine, is not rehearsed.
- The restart is made while the job waits on the tmux backend. A restart with a job on the hc backend is not rehearsed.
- The answers and words come through the HTTP routes. The console bot takes no input from another process.
- No CHANGELOG line: a home notices nothing.
