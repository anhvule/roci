"""The rehearsal instance (`.scratch/live-testing/spec.md`, part 1): a real `roci serve` and a real
`roci runner`, started by `bin/start.sh` from a throwaway home and stopped by `bin/stop.sh`.

    _home.py        builds the home, starts and stops the instance, and reads what it stored
    hc_tmux.py      the `hc` the scripts call: system terminals on a private tmux server
    stub_agent.py   what the pack's worker runs in place of an agent
    fake_agent.py   what the core's own agent turns run in place of an agent CLI
    pack/           the rehearsal pack: one workflow, one worker, no triggers
"""
