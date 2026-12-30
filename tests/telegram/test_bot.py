"""The transport: the whitelist, normalize, the Bot API wrapper (no network), the keyboard."""

import io
import json
import unittest
import urllib.error

from roci.telegram.bot import Bot, BotAPI, ConsoleBot, TelegramError, markup, normalize, whitelist

from ._util import OTHER_ID, OWNER_ID, TOKEN_LIKE, private, tap


class WhitelistTest(unittest.TestCase):
    def test_owner_in_private_chat_passes(self):
        self.assertTrue(whitelist(private(1, "hi"), OWNER_ID))
        self.assertTrue(whitelist(tap(2, "t:1:0", 5), OWNER_ID))

    def test_another_user_is_dropped(self):
        self.assertFalse(whitelist(private(1, "hi", from_id=OTHER_ID), OWNER_ID))
        self.assertFalse(whitelist(tap(2, "t:1:0", 5, from_id=OTHER_ID), OWNER_ID))

    def test_group_chat_is_dropped_even_from_the_owner(self):
        for kind in ("group", "supergroup", "channel"):
            self.assertFalse(whitelist(private(1, "hi", chat_type=kind, chat_id=-100), OWNER_ID))
            self.assertFalse(whitelist(tap(2, "t:1:0", 5, chat_type=kind), OWNER_ID))

    def test_private_chat_with_another_id_is_dropped(self):
        self.assertFalse(whitelist(private(1, "hi", chat_id=OTHER_ID), OWNER_ID))

    def test_malformed_and_missing_ids_are_dropped(self):
        for u in (None, {}, {"update_id": 1}, {"message": {"text": "x"}},
                  {"message": {"from": {"id": str(OWNER_ID)}, "chat": {"id": OWNER_ID, "type": "private"}}},
                  {"message": {"from": {"id": True}, "chat": {"id": True, "type": "private"}}}):
            self.assertFalse(whitelist(u, OWNER_ID))
        self.assertFalse(whitelist(private(1, "hi"), None))
        self.assertFalse(whitelist(private(1, "hi", from_id=1, chat_id=1), True))

    def test_normalize_applies_the_whitelist_first(self):
        self.assertIsNone(normalize(private(1, "hi", from_id=OTHER_ID), OWNER_ID))
        n = normalize(private(1, "hello", reply_to=55), OWNER_ID)
        self.assertEqual((n["type"], n["text"], n["reply_to"]), ("text", "hello", 55))
        u = private(2, "that", reply_to=56)
        u["message"]["reply_to_message"]["text"] = "full message"
        u["message"]["quote"] = {"text": "part"}
        n = normalize(u, OWNER_ID)
        self.assertEqual((n["quote"], n["replied_text"]), ("part", "full message"))
        n = normalize(tap(3, "t:9:1", 77), OWNER_ID)
        self.assertEqual((n["type"], n["data"], n["msg_id"], n["callback_id"]), ("tap", "t:9:1", 77, "cb3"))
        self.assertEqual(normalize(private(4, None, photo=[{}]), OWNER_ID)["type"], "other")
        fwd = normalize(private(5, "fwd", forward_date=1, forward_sender_name="Alex"), OWNER_ID)
        self.assertEqual((fwd["type"], fwd["text"], fwd["forwarded"], fwd["forwarded_from"]),
                         ("text", "fwd", True, "Alex"))
        self.assertEqual(normalize(private(6, None, forward_date=1), OWNER_ID)["type"], "other")


class FakeResp:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class BotApiTest(unittest.TestCase):
    def test_call_posts_json_and_returns_result(self):
        seen = []

        def opener(req, timeout):
            seen.append((req.full_url, json.loads(req.data), timeout))
            return FakeResp({"ok": True, "result": {"message_id": 9}})
        bot = Bot(BotAPI(TOKEN_LIKE, opener=opener), OWNER_ID)
        self.assertEqual(bot.send("hi", [[{"text": "A", "data": "t:1:0"}]], quiet=True), 9)
        url, params, _ = seen[0]
        self.assertTrue(url.endswith("/sendMessage"))
        self.assertEqual(params["chat_id"], OWNER_ID)
        self.assertTrue(params["disable_notification"])
        self.assertEqual(params["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "t:1:0")

    def test_download_photo_uses_getfile_and_bounds_the_read(self):
        from roci.telegram.bot import PHOTO_MAX_BYTES

        photo = b"\xff\xd8\xfffake JPEG"
        calls = []

        class PhotoResponse(io.BytesIO):
            def read(self, size=-1):
                read_limits.append(size)
                return super().read(size)

        read_limits = []

        def opener(req, timeout):
            calls.append(req)
            if req.full_url.endswith("/getFile"):
                return FakeResp({"ok": True, "result": {"file_path": "photos/file_1.jpg"}})
            return PhotoResponse(photo)

        bot = Bot(BotAPI(TOKEN_LIKE, opener=opener), OWNER_ID)
        self.assertEqual(bot.download_photo("photo-id"), photo)
        self.assertEqual(json.loads(calls[0].data), {"file_id": "photo-id"})
        self.assertEqual(calls[1].full_url, f"https://api.telegram.org/file/bot{TOKEN_LIKE}/photos/file_1.jpg")
        self.assertEqual(calls[1].get_method(), "GET")
        self.assertEqual(read_limits, [PHOTO_MAX_BYTES + 1])

    def test_photo_download_failure_does_not_expose_the_url(self):
        def opener(req, timeout):
            if req.full_url.endswith("/getFile"):
                return FakeResp({"ok": True, "result": {"file_path": "photos/file_1.jpg"}})
            raise urllib.error.URLError("refused " + req.full_url)

        with self.assertRaises(TelegramError) as cm:
            BotAPI(TOKEN_LIKE, opener=opener).download_photo("photo-id")
        self.assertNotIn(TOKEN_LIKE, str(cm.exception))

    def test_errors_never_carry_the_token(self):
        def down(req, timeout):
            raise urllib.error.URLError("refused " + req.full_url)
        with self.assertRaises(TelegramError) as cm:
            BotAPI(TOKEN_LIKE, opener=down).call("getMe")
        self.assertNotIn(TOKEN_LIKE, str(cm.exception))
        self.assertTrue(cm.exception.retryable)

        def refused(req, timeout):
            return FakeResp({"ok": False, "error_code": 400, "description": "Bad Request: chat not found"})
        with self.assertRaises(TelegramError) as cm:
            BotAPI(TOKEN_LIKE, opener=refused).call("sendMessage", {"text": "x"})
        self.assertFalse(cm.exception.retryable)

        def limited(req, timeout):
            return FakeResp({"ok": False, "error_code": 429, "description": "Too Many Requests",
                             "parameters": {"retry_after": 7}})
        with self.assertRaises(TelegramError) as cm:
            BotAPI(TOKEN_LIKE, opener=limited).call("sendMessage", {"text": "x"})
        self.assertTrue(cm.exception.retryable)
        self.assertEqual(cm.exception.retry_after, 7)

    def test_edit_ignores_not_modified(self):
        def opener(req, timeout):
            return FakeResp({"ok": False, "error_code": 400, "description": "Bad Request: message is not modified"})
        bot = Bot(BotAPI(TOKEN_LIKE, opener=opener), OWNER_ID)
        bot.edit(5, "same")
        bot.edit_rows(5, [])

    def test_the_buttons_of_a_message_change_alone(self):
        sent = []

        def opener(req, timeout):
            sent.append((req.full_url.rsplit("/", 1)[-1], json.loads(req.data)))
            return FakeResp({"ok": True, "result": True})
        Bot(BotAPI(TOKEN_LIKE, opener=opener), OWNER_ID).edit_rows(5, [[{"text": "Send", "data": "t:1:0"}]])
        (method, body), = sent
        self.assertEqual((method, body["message_id"], body["chat_id"]), ("editMessageReplyMarkup", 5, OWNER_ID))
        self.assertEqual(body["reply_markup"], {"inline_keyboard": [[{"text": "Send", "callback_data": "t:1:0"}]]})
        self.assertNotIn("text", body)

    def test_markup_limits(self):
        kb = markup([[{"text": "x" * 100, "data": "t:" + "9" * 80}], [{"text": "PR", "url": "https://e.x/1"}]])
        b = kb["inline_keyboard"][0][0]
        self.assertLessEqual(len(b["text"]), 60)
        self.assertLessEqual(len(b["callback_data"].encode()), 64)
        self.assertEqual(kb["inline_keyboard"][1][0]["url"], "https://e.x/1")


class ConsoleBotTest(unittest.TestCase):
    def test_same_surface_without_network(self):
        out = io.StringIO()
        b = ConsoleBot(out=out)
        mid = b.send("hello", [[{"text": "Stop", "data": "t:1:0"}]])
        b.edit(mid, "bye")
        b.answer_callback("cb", "ok")
        b.feed({"update_id": 3})
        self.assertEqual(b.get_updates(None, 0), [{"update_id": 3}])
        self.assertEqual(b.get_updates(4, 0), [])
        self.assertIn("hello", out.getvalue())
        self.assertEqual(b.get_me()["username"], "console")

    def test_lists_keep_only_the_recent_tail(self):
        b = ConsoleBot()
        for i in range(ConsoleBot.KEEP + 50):
            b.edit(b.send(f"m{i}"), f"e{i}")
            b.answer_callback(f"cb{i}", "ok")
        for lst in (b.sent, b.edits, b.answers):
            self.assertEqual(len(lst), ConsoleBot.KEEP)
        self.assertEqual(b.sent[-1]["text"], f"m{ConsoleBot.KEEP + 49}")
        self.assertEqual(b.sent[0]["text"], "m50")

    def test_text_is_clipped_in_utf16_units(self):
        b = ConsoleBot()
        b.send("\U0001F600" * 2500)                      # 5000 units, 2500 characters
        self.assertEqual(len(b.sent[-1]["text"]), 2000)
        kb = markup([[{"text": "\U0001F600" * 40, "data": "t:1:0"}]])
        self.assertEqual(len(kb["inline_keyboard"][0][0]["text"]), 30)


if __name__ == "__main__":
    unittest.main()
