"""The rehearsal instance (`.scratch/live-testing/spec.md`, part 1): a real `roci serve` and a real
`roci runner`, started by `bin/start.sh` from a throwaway home and stopped by `bin/stop.sh`.

    _home.py        builds the home, starts and stops the instance, and reads what it stored
    hc_tmux.py      the `hc` the scripts, the hc backend and a key press call, on a private tmux server
    stub_agent.py   what the pack's workers run in place of an agent: it follows a script
    fake_agent.py   what the core's own agent turns run in place of an agent CLI
    pack/           the rehearsal pack: two workflows of one job, two workers, no triggers

    test_start_stop.py   it starts and stops, and the stand-in programs on their own
    test_job.py          it plays a job from start to done
"""
