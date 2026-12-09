"""Hand-run live check (not in the suite): Telegram `getMe` with the Keychain token.

    python3 roci/core/tests/telegram/live_getme.py

Prints the bot's username only. Sends no message. The token is never printed.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from roci.secrets import secret  # noqa: E402
from roci.telegram.bot import Bot, BotAPI, TelegramError  # noqa: E402


def main() -> int:
    token = secret("roci-telegram")
    if not token:
        print("no token (Keychain roci-telegram or ROCI_TELEGRAM_TOKEN)")
        return 1
    try:
        me = Bot(BotAPI(token), 0).get_me()
    except TelegramError as e:
        print(f"getMe failed: {str(e).replace(token, '[secret]')}")
        return 1
    print(f"getMe: username={me.get('username')} is_bot={me.get('is_bot')}")
    return 0 if me.get("username") == "roci_crew_ops_bot" else 1


if __name__ == "__main__":
    sys.exit(main())
