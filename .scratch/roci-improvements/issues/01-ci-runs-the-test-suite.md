# 01: CI runs the test suite

**What to build:** Every push to any branch gets an automatic pass or fail check from GitHub Actions. The check runs the full unittest suite, with the same command the project instructions give, on Python 3.11 and on Python 3.13. Chrome is installed on the runner so the board's browser tests run instead of skipping.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] A push to a branch shows a check that is green when the suite passes and red when it fails
- [x] The suite runs on both Python 3.11 and Python 3.13
- [x] The board's browser tests report as run, not skipped
- [x] Nothing is added that the package imports at run time; the runtime stays standard library only
- [x] Lands as its own branch and pull request (the owner asked for a PR per ticket)
