"""The runtime: the threads around the pure engine (CONTRACTS § 6, § 8, § 9, § 10).

    loop.CoreLoop         wake on a new event or every 30 s, `Core.step(now)`, one `tick` a minute
    triggers.TriggerRunner  poll each pack trigger on its interval, cursors, back off on errors
    schedule.Scheduler    `[[schedule]]` cron rows -> `schedule.fired` + the configured goal
    effects.EffectWorker  send pending effects under policy, dry run unless `[effects] live`
    timers                due timers -> `timer.fired`; when the loop should wake next
    questions.QuestionRouter  the § 9 routing order as commands
    ctx.Ctx               the `ctx` adapters get (§ 8)

`roci.daemon` wires them together.
"""
