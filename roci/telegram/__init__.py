"""Telegram (CONTRACTS § 14): the owner's channel.

    bot.py       transport only: long poll, send, edit, answer a tap; the whitelist; ConsoleBot
    html.py      Telegram HTML: the one escaping helper, links, scrub per text node, split, check (pure)
    render.py    one HTML template per message kind, the 3800-unit parts, the secret scrub (pure)
    samples.py   one sample per template; `python3 -m roci.telegram.samples --config … [--send]`
    service.py   the daemon service: state -> messages (tracked in `tg_sent`), taps, typed text, commands
    effect.py    the `telegram.send` effect
"""
