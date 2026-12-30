# The bug pack ranks by code and reproduces nothing itself

The `bug` pack reads, ranks, asks and reports. It never builds an app or drives a simulator: reproducing a bug is done by an **investigator**, a goal kind the home names, as the feature pack's `builder` is. Which bugs of a release are dropped or ranked is computed by a pure hook from fetched numbers, not by an agent.

The first plan gave the pack its own reproducer: worktrees per release, builds, a simulator, a test account, a script that judges the recording. The owner's build harness already has all of that, stricter, inside its investigate run (a throwaway worktree at a ref, one simulator per run, typing a secret without showing it, a reproduction that must fail on the deployed ref, capped and scrubbed reads of production), and its own decision record says the orchestrator holds no copy of the harness's rules. A second copy here would drift from it.

## Considered options

- **A reproducer in the pack.** Rejected: the duplication above, and the core would grow rules about one platform's tools.
- **The pack names the harness directly.** Rejected: a built-in pack names no install. A home's goal kind is the seam the feature pack already uses.
- **The analyst ranks the crash list.** Rejected: two readings of one list rank differently, and no row could be explained.

## Consequences

- A home without an investigator gets the release review, the diagnosis by reading, and the bug report, never a reproduction. The diagnosis then says "not verified".
- The control run, the recording and its check, and the costlier means for a bug that does not reproduce are work for the investigator's own repo, not for this one.
- The pack and the investigator meet at a fixed shape of data: the verdict, the reproduction and control results, the suspect change and the paths of the evidence. The pack reads nothing else of the investigator's.
- The pack uses the harness's words for the shared ideas (diagnosis, verdict, reproduction), so one bug reads the same in both.
- The numbers per bug arrive in a fixed shape also when an agent had to read them; the hook ranks either way. What needs judgement stays with the analyst and is marked so on the card.
