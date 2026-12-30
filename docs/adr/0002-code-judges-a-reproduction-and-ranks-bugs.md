# Code, not an agent, judges a reproduction and ranks the bugs of a release

In the `bug` pack two verdicts are computed by code from recorded data: whether a run reproduced a bug (a script compares the new crash log with the recording's time span and with the bug's own stack frames), and which bugs of a release are dropped or ranked (a pure hook applies the floors and the bands to fetched numbers). An agent that did a reproduction wants it to count, and two agent readings of the same crash list rank differently, so the owner could trust neither a bug report nor a release review without checking it by hand.

## Considered options

- **The reproducer says whether it reproduced.** How the process ran before. Rejected: it reported crashes that were a different bug, or that fell outside the recording.
- **A second agent reviews the evidence.** Rejected as the judge: it costs a session per bug and is still a reading. A reviewer does read the finished bug report, but after the script, and it cannot overrule it.
- **The analyst ranks the crash list.** Rejected: the order could not be repeated or explained row by row.

## Consequences

- The numbers per bug must arrive in a fixed shape, also when an agent had to read them from a source that only an agent can open. The hook ranks either way.
- A bug that is not a crash needs an observation that leaves an artifact a script can find. The owner agrees that observation before a build is spent.
- What needs judgement stays with the analyst and is marked as such on the card: merging bugs with one cause, "fixed on the default branch", "inside an SDK", "an open bug report covers it".
- A run that crashed with other frames is reported as a different bug, not as a failure.
