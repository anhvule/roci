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

**Status:** ready-for-agent

- [ ] The four tests pass 20 times in a row here and in CI
- [ ] Each of five deliberate breaks of the product is caught: words typed twice, a key not pressed, `job.result` refused, a second terminal after the restart, the question asked twice
- [ ] `python3 -m tests.leakcheck discover -s tests -t .` passes
- [ ] Lands as its own branch and pull request
