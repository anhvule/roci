"""The export of the crash source as the source of a release review (`source = "bigquery"`), and the daily reviews of a new
release (`schedule = true`). The vendor's command line is faked: no query runs, and no crash source or tracker is asked."""

import io
import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

from roci.config import parse_config
from roci.engine.sim import Simulator
from roci.model import Event
from roci.packs import LoadError
from roci.runtime import on_event as OE
from roci.runtime.ctx import Ctx
from roci.runtime.triggers import TriggerRunner
from roci.store import Store

from .test_bug_pack import CORE_PACK, JIRA, PACK, UNTIL, load
from .test_files import script
from .test_review import CODE, CONFIG, NO_MARKS, bug, numbers

TABLES = {"crashes": "proj-1.crashes.shop_app", "sessions": "proj-1.sessions.shop_app"}
EXPORT = 'export = { crashes = "proj-1.crashes.shop_app", sessions = "proj-1.sessions.shop_app" }\n'
SHOP = '[[pack.bug.repos]]\nname = "shop"\npath = "/work/shop"\ntag = "v{release}"\n'
BQ = '[pack.bug]\nsource = "bigquery"\nsource_tools = ["mcp__crashes__read"]\n' + SHOP + EXPORT
DAILY = BQ.replace("[pack.bug]\n", "[pack.bug]\nschedule = true\n")
INPUTS = {"task": "numbers", "release": "4.2.0", **TABLES}
RELEASE = [{"users": "20000", "crashed": "180"}]
KEY, DEFAULT = "max_bytes_billed", 10_000_000_000      # the limit of the bytes one query may bill, and what it is when nothing is set
OWN = BQ.replace("[pack.bug]\n", "[pack.bug]\nmax_bytes_billed = 5_000_000\n")
OVER = ("BigQuery error in query operation: Error processing job 'proj-1:bqjob_r1f3_1': Query exceeded limit for bytes billed: "
        "5000000. 20971520 or higher required.")
REFUSED = {"over_limit": {"key": KEY, "limit": 5_000_000, "needs": 20_971_520}}
ROW = {"id": "c1", "frame": {"file": "Cart.swift", "line": "42", "symbol": "Cart.total()"}, "users": "120", "events": "360",
       "releases": ["4.2.0", "4.1.0"], "os": ["17.4", "16.2"], "timed": "300", "early": "40", "day1": "10", "day2": "20", "day3": "30"}


def export():
    """The module that queries the export, as the pack loads it."""
    return sys.modules[load().load_class("adapters.export.Releases", "bug").__module__]


def hooks():
    return load().pack("bug").hooks


def row(name="c1", **more):
    return {**ROW, "id": name, **more}


def limits(calls):
    """The limit that each command line carries: one flag of the vendor's, or none."""
    return [[a for a in argv if "bytes_billed" in a] for argv in calls]


class Asked:
    """The command line in place of the vendor's: it keeps what was asked, and answers the query about the release, the one
    about its crashes, and the one that counts users, each with what the test gave it."""

    def __init__(self, crashes=(), release=RELEASE, counted=()):
        self.crashes, self.release, self.counted, self.calls = list(crashes), release, list(counted), []

    def __call__(self, sql, params):
        self.calls.append((sql, dict(params)))
        if "ids" in params:
            return [{"users": str(self.counted.pop(0))}]
        return self.crashes if "issue_id" in sql else self.release

    def sql(self):
        return "\n".join(s for s, _ in self.calls)


class ScriptTest(unittest.TestCase):
    """The script that queries the export, with the command line faked."""

    def setUp(self):
        self.x = export()

    def numbers(self, *rows, name="4.2.0", **more):
        """What the script reports for the release `name`, when the query about its crashes gives `rows`."""
        self.asked = Asked(rows, **more)
        return self.x.numbers({**INPUTS, "release": name}, self.asked)

    def one(self, **more):
        return self.numbers(row(**more))["bugs"][0]

    def test_the_numbers_come_in_the_fixed_shape_of_a_review(self):
        got = self.numbers(row(), row("c2", users="7", events="9", releases=["4.2.0"], os=["17.4"], frame=None))
        self.assertEqual(got["bugs"][0], {
            "id": "c1", "title": "Cart.total() (Cart.swift:42)", "link": "", "users": 120, "events": 360, "new": False, "startup": False,
            "rising": True, "releases": ["4.1.0", "4.2.0"], "os": ["16.2", "17.4"]})
        self.assertEqual((got["users"], got["crash_free"], [b["id"] for b in got["bugs"]]), (20000, 0.991, ["c1", "c2"]))
        checked, problems = hooks().review_numbers(got)
        self.assertEqual((problems, checked), ([], got), "what the hook of a review accepts, with nothing left out")

    def test_the_crashes_are_in_the_order_of_their_users_whatever_the_query_gave(self):
        got = self.numbers(row("b", users="5"), row("c", users="90"), row("a", users="5"))
        self.assertEqual([b["id"] for b in got["bugs"]], ["c", "a", "b"])

    def test_new_is_only_a_crash_with_no_event_in_a_release_before(self):
        for releases, new in ((["4.2.0"], True), (["4.2.0", "4.3.0"], True), (["4.1.9", "4.2.0"], False), (["4.2.0", "3.9"], False),
                              (["4.2", "4.2.0"], True), (["4.2.0", "nightly"], False), ([], False)):
            with self.subTest(releases):
                self.assertIs(self.one(releases=releases)["new"], new)
        for releases in (["trunk"], ["4.2.0"], ["trunk", "4.2.0"]):
            with self.subTest(releases, of="trunk"):
                self.assertIs(self.numbers(row(releases=releases), name="trunk")["bugs"][0]["new"], False, "a release without a number is never before or after")

    def test_at_startup_is_half_of_its_events_in_the_first_seconds_of_their_session(self):
        for timed, early, startup in (("10", "5", True), ("10", "4", False), ("3", "3", True), ("0", "0", False), (None, None, False)):
            with self.subTest(timed=timed, early=early):
                self.assertIs(self.one(timed=timed, early=early)["startup"], startup)

    def test_rising_is_more_users_on_each_of_the_last_three_whole_days(self):
        for days, rising in ((("1", "2", "3"), True), (("0", "5", "9"), True), (("2", "2", "3"), False), (("1", "3", "2"), False),
                             (("3", "2", "1"), False), ((None, None, None), False)):
            with self.subTest(days):
                self.assertIs(self.one(day1=days[0], day2=days[1], day3=days[2])["rising"], rising)

    def test_a_crash_without_a_frame_is_named_by_its_id(self):
        self.assertEqual(self.one(frame=None)["title"], "Crash c1")
        self.assertEqual(self.one(frame={"file": None, "line": None, "symbol": "abort"})["title"], "abort")
        self.assertEqual(self.one(frame={"file": "a.c", "line": None, "symbol": None})["title"], "a.c")

    def test_the_release_is_a_parameter_and_never_part_of_the_query(self):
        words = "4.2.0' OR 1=1 --"
        self.numbers(row(), name=words)
        self.assertEqual(len(self.asked.calls), 2, "one query about the release, one about its crashes")
        for sql, params in self.asked.calls:
            self.assertNotIn("1=1", sql)
            self.assertEqual((params["release"], params["days"]), (words, self.x.DAYS))
            self.assertIn("@release", sql)
        for table in TABLES.values():
            self.assertIn(f"`{table}`", self.asked.sql())

    def test_fatal_crashes_only_and_no_identifier_of_a_user_is_read_out(self):
        got = self.numbers(row())
        for sql, _ in self.asked.calls:
            self.assertEqual(sql.count("'FATAL'"), sql.count(f"`{TABLES['crashes']}`"), "each reading of the crash events")
            self.assertGreater(sql.count("'FATAL'"), 0)
        for name in ("user.id", "user.email", "user.name"):
            self.assertNotIn(name, self.asked.sql())
        self.assertEqual(sorted(got["bugs"][0]), sorted(["id", "title", "link", "users", "events", "new", "startup", "rising", "releases", "os"]))

    def test_a_release_nobody_ran_is_said_and_not_reported_as_numbers(self):
        for release in ([{"users": "0", "crashed": "0"}], []):
            with self.subTest(release), self.assertRaises(RuntimeError) as cm:
                self.numbers(row(), name="9.9", release=release)
            for part in ("9.9", TABLES["sessions"]):
                self.assertIn(part, str(cm.exception))

    def test_more_users_with_a_crash_than_users_leaves_the_share_out(self):
        self.assertIsNone(self.numbers(row(), release=[{"users": "100", "crashed": "140"}]).get("crash_free"))
        self.assertEqual(self.numbers(release=[{"users": "100", "crashed": "0"}]), {"users": 100, "crash_free": 1.0, "bugs": []})

    def test_the_users_of_a_merged_bug_are_counted_once_each(self):
        asked = Asked(counted=[200, 31])
        got = self.x.count({"task": "count", "release": "4.2.0", **TABLES, "groups": [["c1", "c2"], ["c7", "c8", "c9"]]}, asked)
        self.assertEqual(got, {"groups": [{"ids": ["c1", "c2"], "users": 200}, {"ids": ["c7", "c8", "c9"], "users": 31}]})
        self.assertEqual([p["ids"] for _, p in asked.calls], [["c1", "c2"], ["c7", "c8", "c9"]])
        for sql, params in asked.calls:
            self.assertEqual(params["release"], "4.2.0")
            for part in ("COUNT(DISTINCT", "@ids", "@release", "'FATAL'", f"`{TABLES['crashes']}`"):
                self.assertIn(part, sql)
            self.assertNotIn("c1", sql)

    def test_the_command_line_gets_the_query_and_its_parameters_as_arguments(self):
        argv = self.x.command("SELECT 1", {"release": "4.2.0", "days": 90, "ids": ["a", 'b"c']}, "proj-1")
        self.assertEqual(argv, ["bq", "--quiet", "--headless", "--format=json", "--project_id=proj-1", "query", "--nouse_legacy_sql",
                                f"--max_rows={self.x.MAX_ROWS}", f"--maximum_bytes_billed={DEFAULT}", "--parameter=release:STRING:4.2.0", "--parameter=days:INT64:90",
                                '--parameter=ids:ARRAY<STRING>:["a", "b\\"c"]', "SELECT 1"])

    def test_what_the_command_line_prints_is_read_as_rows(self):
        seen = []

        def run(code, out, err=""):
            return lambda argv: seen.append(argv) or (code, out, err)
        self.assertEqual(self.x.query("SELECT 1", {"days": 3}, "proj-1", run(0, '[{"release": "4.2.0"}]\n')), [{"release": "4.2.0"}])
        self.assertEqual(seen[0], self.x.command("SELECT 1", {"days": 3}, "proj-1"))
        self.assertEqual(self.x.query("SELECT 1", {}, "proj-1", run(0, "")), [], "no row at all")
        for code, out, err, why in ((1, "", "Access Denied: Table proj-1:crashes.shop_app", "Access Denied"), (2, "Error in query string", "", "Error in query"),
                                    (0, "Waiting on job", "", "Waiting on job"), (0, '{"a": 1}', "", "rows"), (None, "", "", "could not be run")):
            with self.subTest(why), self.assertRaises(RuntimeError) as cm:
                self.x.query("SELECT 1", {}, "proj-1", run(code, out, err))
            self.assertIn(why, str(cm.exception))

    def test_the_command_line_carries_the_limit_as_a_flag_of_the_query(self):
        for limit, flags in ((5_000_000, ["--maximum_bytes_billed=5000000"]), (1, ["--maximum_bytes_billed=1"]), (0, [])):
            with self.subTest(limit):
                argv = self.x.command("SELECT 1", {"days": 3}, "proj-1", limit)
                self.assertEqual(limits([argv]), [flags])
                self.assertEqual(argv[-1], "SELECT 1")
                self.assertEqual([a for a in argv if a not in flags], [a for a in self.x.command("SELECT 1", {"days": 3}, "proj-1") if "bytes_billed" not in a])
                for flag in flags:
                    self.assertGreater(argv.index(flag), argv.index("query"), "it is a flag of the command `query`")
        self.assertEqual(self.x.MAX_BYTES, DEFAULT)
        self.assertEqual(limits([self.x.command("SELECT 1", {}, "proj-1")]), [[f"--maximum_bytes_billed={DEFAULT}"]], "no limit named: the default one")

    def refused(self, words, limit=5_000_000, err=""):
        """The error of a query that the command line answers with these words, and what was sent."""
        seen = []
        with self.assertRaises(RuntimeError) as cm:
            self.x.query("SELECT 1", {"days": 3}, "proj-1", lambda argv: seen.append(argv) or (1, words, err), limit)
        return cm.exception, seen

    def test_a_query_over_the_limit_fails_with_the_key_the_limit_and_what_it_needed(self):
        for words, err in ((OVER, ""), ("", OVER), ("Waiting on bqjob_r1f3_1 ... (0s) Current status: DONE\n" + OVER, "")):
            with self.subTest(words=words, err=err):
                e, seen = self.refused(words, err=err)
                for part in (KEY, "[pack.bug]", "5,000,000 bytes", "20,971,520"):
                    self.assertIn(part, str(e))
                self.assertLessEqual(len(str(e)), 500, "the summary of a job holds so much")
                self.assertEqual(e.data, REFUSED)
                self.assertEqual(limits(seen), [["--maximum_bytes_billed=5000000"]], "asked once, and not again with a higher limit")

    def test_what_it_needed_is_said_only_when_the_vendor_says_it(self):
        for words in ("Query exceeded limit for bytes billed: 5000000.", '{"reason": "bytesBilledLimitExceeded", "message": "refused"}'):
            with self.subTest(words):
                e, seen = self.refused(words)
                self.assertEqual(re.findall(r"\d[\d,]*", str(e)), ["5,000,000"], "the limit, and no number that is guessed")
                self.assertIn(KEY, str(e))
                self.assertEqual(e.data, {"over_limit": {"key": KEY, "limit": 5_000_000, "needs": None}})
                self.assertEqual(len(seen), 1)

    def test_another_failure_is_not_blamed_on_the_limit(self):
        for words, limit in (("Access Denied: Table proj-1:crashes.shop_app", 5_000_000), (OVER, 0)):
            with self.subTest(words, limit=limit):
                e, _ = self.refused(words, limit)
                self.assertIn(words[-40:], str(e), "the vendor's words")
                self.assertNotIn(KEY, str(e))
                self.assertFalse(getattr(e, "data", None))


class JobTest(unittest.TestCase):
    """The script worker of the pack runs it: the job reports what the query gave, or why there is nothing."""

    def setUp(self):
        self.files, self.calls = script(), []

    def bq(self, answers):
        def run(argv, **kw):
            self.calls.append((argv, kw))
            out = answers.pop(0)
            return subprocess.CompletedProcess(argv, 1, b"", out.encode()) if isinstance(out, str) else \
                subprocess.CompletedProcess(argv, 0, json.dumps(out).encode(), b"")
        return mock.patch("subprocess.run", run)

    def test_the_task_numbers_asks_the_command_line_twice_and_reports_the_fixed_shape(self):
        with self.bq([RELEASE, [row()]]):
            got = self.files.run(dict(INPUTS), None)
        self.assertEqual((got["users"], got["bugs"][0]["users"], got["bugs"][0]["title"]), (20000, 120, "Cart.total() (Cart.swift:42)"))
        self.assertEqual([a[:6] for a, _ in self.calls], [["bq", "--quiet", "--headless", "--format=json", "--project_id=proj-1", "query"]] * 2)
        for _, kw in self.calls:
            self.assertFalse(kw.get("shell"))
            self.assertTrue(kw.get("timeout"))

    def test_the_task_count_reports_the_users_of_each_group(self):
        with self.bq([[{"users": "200"}]]):
            got = self.files.run({"task": "count", "release": "4.2.0", **TABLES, "groups": [["c1", "c2"]]}, None)
        self.assertEqual(got, {"groups": [{"ids": ["c1", "c2"], "users": 200}]})
        self.assertIn('--parameter=ids:ARRAY<STRING>:["c1", "c2"]', self.calls[0][0])

    def test_a_query_that_is_refused_fails_the_job_with_the_vendors_words(self):
        with self.bq(["Not found: Table proj-1:crashes.shop_app"]), self.assertRaises(RuntimeError) as cm:
            self.files.run(dict(INPUTS), None)
        self.assertIn("Not found: Table", str(cm.exception))

    def sent(self):
        return limits(argv for argv, _ in self.calls)

    def both(self, **limit):
        """The task `numbers`, then the task `count` with two groups: four queries."""
        with self.bq([RELEASE, [row()], [{"users": "200"}], [{"users": "31"}]]):
            self.files.run({**INPUTS, **limit}, None)
            self.files.run({"task": "count", "release": "4.2.0", **TABLES, "groups": [["c1", "c2"], ["c7", "c8"]], **limit}, None)
        return self.sent()

    def test_every_query_of_both_tasks_carries_the_limit_of_its_inputs(self):
        self.assertEqual(self.both(**{KEY: 5_000_000}), [["--maximum_bytes_billed=5000000"]] * 4)

    def test_a_job_that_names_no_limit_gets_the_default_one(self):
        self.assertEqual(self.both(), [[f"--maximum_bytes_billed={DEFAULT}"]] * 4, "a job that an older core made")

    def test_with_zero_no_query_carries_a_limit(self):
        self.assertEqual(self.both(**{KEY: 0}), [[]] * 4)

    def test_after_a_query_over_the_limit_nothing_runs_again(self):
        with self.bq([OVER, [row()]]), self.assertRaises(RuntimeError) as cm:
            self.files.run({**INPUTS, KEY: 5_000_000}, None)
        self.assertEqual((cm.exception.data, self.sent()), (REFUSED, [["--maximum_bytes_billed=5000000"]]), "the query about the crashes is not sent")
        self.calls.clear()
        groups = [["c1", "c2"], ["c7", "c8"], ["c9", "c0"]]
        with self.bq([[{"users": "200"}], OVER, [{"users": "31"}]]), self.assertRaises(RuntimeError) as cm:
            self.files.run({"task": "count", "release": "4.2.0", **TABLES, "groups": groups, KEY: 5_000_000}, None)
        self.assertEqual((cm.exception.data, self.sent()), (REFUSED, [["--maximum_bytes_billed=5000000"]] * 2), "the third group is not counted")

    def result(self, answers, **limit):
        """What the script says to the core at the end of a job `numbers`: the arguments of `roci result`, and what it is given."""
        said = []
        job = io.BytesIO(json.dumps({"job": {"inputs": {**INPUTS, **limit}}}).encode())
        with self.bq(answers), mock.patch.object(self.files, "_call", lambda name, *args, text="": said.append((name, args, text)) or ""), \
                mock.patch("urllib.request.urlopen", lambda *a, **kw: job), mock.patch.dict(os.environ, {"ROCI_URL": "http://127.0.0.1:1", "ROCI_JOB": "J-1"}), \
                mock.patch.object(sys, "argv", ["files.py"]):
            self.files.main()
        [(name, args, text)] = said
        self.assertEqual((name, args[:3]), ("roci", ("result", "--failed", "--summary")))
        return args[3:], text

    def test_the_job_fails_with_the_key_and_the_limit_and_reports_that_it_was_the_limit(self):
        (summary, *rest), text = self.result([OVER], **{KEY: 5_000_000})
        for part in (KEY, "5,000,000", "20,971,520"):
            self.assertIn(part, summary)
        self.assertEqual((rest, json.loads(text)), (["--data", "-"], REFUSED))
        self.assertEqual(len(self.calls), 1)

    def test_a_job_that_fails_for_another_reason_reports_its_words_only(self):
        (summary, *rest), text = self.result(["Not found: Table proj-1:crashes.shop_app"])
        self.assertIn("Not found: Table", summary)
        self.assertEqual((rest, text), ([], ""))

    def test_each_task_has_its_last_words(self):
        self.assertTrue(self.files.DONE["numbers"] and self.files.DONE["count"])

    def test_no_worker_is_new(self):
        self.assertEqual(sorted(n for n in load(BQ).workers if n.startswith("bug-")), ["bug-analyst", "bug-files", "bug-reviewer"])


class RankTest(unittest.TestCase):
    """With the users of a merged bug counted exactly, the rank takes that number; without, the largest as before."""

    def setUp(self):
        self.h = hooks()

    def rank(self, merged, *bugs):
        got = self.h.review_rank(numbers(bugs), {"merged": [merged], "marks": []}, CONFIG)
        return got, self.h.review_text("shop", "4.2.0", numbers(bugs), got, CONFIG)

    def test_a_merged_bug_has_its_counted_users_and_says_so(self):
        got, text = self.rank({"ids": ["a", "b"], "cause": "one total", "users": 100}, bug("a", 60), bug("b", 50))
        [b] = got["ranked"]
        self.assertEqual((b["users"], b["sum"], b["band"], b["share"], b.get("exact")), (100, 110, 1, 0.01, True))
        self.assertIn("P1 Crash a: 100 users (1 %), 220 events. P1 by its share. 2 crashes with one cause, each user counted once: one total.", text)
        self.assertNotIn("between", text)

    def test_without_a_count_it_has_the_users_of_the_largest_as_before(self):
        got, text = self.rank({"ids": ["a", "b"], "cause": "one total"}, bug("a", 60), bug("b", 50))
        [b] = got["ranked"]
        self.assertEqual((b["users"], b["band"]), (60, 2))
        self.assertNotIn("exact", b)
        self.assertIn("between 60 and 110 users (0.6 %)", text)
        self.assertIn("it has the users of the largest", text)

    def test_a_count_of_other_crashes_than_the_merged_ones_is_not_taken(self):
        got, _ = self.rank({"ids": ["a", "b", "gone"], "cause": "one total", "users": 100}, bug("a", 60), bug("b", 50))
        self.assertEqual((got["ranked"][0]["users"], got["ranked"][0].get("exact")), (60, None))

    def test_the_order_is_by_the_counted_users(self):
        got, _ = self.rank({"ids": ["a", "b"], "cause": "one", "users": 100}, bug("a", 60), bug("b", 50), bug("c", 90, startup=True))
        self.assertEqual([b["ids"][0] for b in got["ranked"]], ["a", "c"])


class LoadTest(unittest.TestCase):
    def test_the_defaults_leave_all_as_it_was(self):
        c = load().pack("bug").config
        self.assertEqual((c["source"], c["schedule"]), ("mcp", False))

    def test_the_values_an_owner_may_set(self):
        c = load(DAILY).pack("bug").config
        self.assertEqual((c["source"], c["schedule"], c["repos"][0]["export"]), ("bigquery", True, TABLES))
        self.assertEqual(load('[pack.bug]\nsource = "bigquery"\n' + SHOP).pack("bug").config["repos"], [
            {"name": "shop", "path": "/work/shop", "tag": "v{release}"}], "a repo may have no export")
        self.assertEqual(load('[pack.bug]\nsource = "mcp"\n' + SHOP + EXPORT).pack("bug").config["source"], "mcp")

    def test_the_limit_has_a_default_and_a_config_without_it_loads_as_before(self):
        for text in ("", SHOP, BQ, DAILY):
            with self.subTest(text):
                self.assertEqual(load(text).pack("bug").config[KEY], DEFAULT)
        self.assertEqual(export().MAX_BYTES, DEFAULT, "what a job without the key gets is the default of the key")

    def test_the_limit_an_owner_may_set(self):
        for text, n in (("0", 0), ("1", 1), ("5_000_000", 5_000_000), ("5_000_000_000_000", 5 * 10 ** 12)):
            with self.subTest(text):
                self.assertEqual(load(f"[pack.bug]\n{KEY} = {text}\n").pack("bug").config[KEY], n)

    def test_a_limit_that_is_no_whole_number_of_bytes_or_below_zero_stops_the_load(self):
        for text in ("-1", "-5_000_000", "1.5", "10e9", "5000000.0", '"10GB"', '"5000000"', "true", "false", "[5000000]", "{ bytes = 5000000 }"):
            with self.subTest(text), self.assertRaises(LoadError) as cm:
                load(f"[pack.bug]\n{KEY} = {text}\n")
            self.assertIn(f"home.toml: pack.bug.{KEY}: ", str(cm.exception))
            self.assertIn("bytes", str(cm.exception))

    def test_daily_reviews_without_the_export_stop_the_load_and_say_why(self):
        for text in ("schedule = true", 'schedule = true\nsource = "mcp"'):
            with self.subTest(text), self.assertRaises(LoadError) as cm:
                load(f"[pack.bug]\n{text}\n" + SHOP + EXPORT)
            self.assertIn("home.toml: pack.bug.schedule: ", str(cm.exception))
            for part in ('source = "bigquery"', "mcp"):
                self.assertIn(part, str(cm.exception))

    def test_a_wrong_value_fails_the_load_with_the_key_named(self):
        for text, key in (('source = "sql"', "source"), ("source = 1", "source"), ('schedule = "daily"', "schedule"), ("schedule = 1", "schedule"),
                          ('source = "bigquery"\nschedule = 1', "schedule"), ('source = "bigquery"\nschedule = 0', "schedule")):
            with self.subTest(text), self.assertRaises(LoadError) as cm:
                load(f"[pack.bug]\n{text}\n")
            self.assertIn(f"home.toml: pack.bug.{key}: ", str(cm.exception))
        for text in ('export = "proj-1.crashes.shop_app"', 'export = { crashes = "proj-1.crashes.shop_app" }',
                     'export = { sessions = "proj-1.sessions.shop_app" }', 'export = { crashes = "crashes.shop_app", sessions = "proj-1.sessions.shop_app" }',
                     'export = { crashes = "proj-1.crashes.shop_app", sessions = "proj-1.sessions.shop`; DROP" }',
                     'export = { crashes = "proj-1.crashes.shop_app", sessions = 3 }',
                     'export = { crashes = "proj-1.crashes.shop_app", sessions = "proj-1.sessions.shop_app", users = "proj-1.sessions.users" }'):
            with self.subTest(text), self.assertRaises(LoadError) as cm:
                load(SHOP + text + "\n")
            self.assertIn("home.toml: pack.bug.repos[0].export: ", str(cm.exception))


class FlowTest(unittest.TestCase):
    """A release review whose numbers a script reads from the export. The analyst still judges, with its tools."""

    def start(self, text=BQ, **inputs):
        self.sim = Simulator(load(text, packs=(CORE_PACK, PACK, JIRA)))
        self.addCleanup(self.sim.store.close)
        self.sim.start_goal("release-review", title="Release 4.2.0", inputs={"repo": "shop", "release": "4.2.0", **inputs})

    def report(self, data=None, verdict="ok", summary="s"):
        job = self.sim.store.list_jobs(goal="G-1")[-1]["id"]
        for t, b in (("job.leased", {"runner": "r", "until": UNTIL}), ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": verdict, "summary": summary, "outputs": [{"name": "data", "data": data or {}}]})):
            self.sim.feed({"type": t, "job": job, "body": b})
        return self.sim.goal()["step"]

    def jobs(self, step):
        return [j for j in self.sim.store.list_jobs(goal="G-1") if j["step"] == step]

    def questions(self):
        return [q for q in self.sim.store.list_questions(goal="G-1") if q["state"] == "open"]

    def to_count(self, text=BQ):
        """locate, fetch and judge, where two of three crashes have one cause."""
        self.start(text)
        self.report(CODE)
        self.report(numbers([bug("a", 60), bug("b", 50), bug("c", 40)]))
        return self.report({"merged": [{"ids": ["b", "a"], "cause": "one total"}], "marks": []})

    def test_the_script_fetches_in_place_of_the_analyst(self):
        self.start()
        self.assertEqual(self.report(CODE), "fetch")
        job = self.jobs("fetch")[-1]
        self.assertEqual((job["worker"], job["inputs"]), ("bug-files", {"task": "numbers", "release": "4.2.0", **TABLES, KEY: DEFAULT}))

    def test_what_the_script_reports_is_checked_as_what_the_analyst_reports(self):
        self.start()
        self.report(CODE)
        self.assertEqual(self.report({"users": 0, "bugs": []}), "fetch")
        self.assertEqual(self.jobs("fetch")[-1]["worker"], "bug-files")
        self.assertEqual(self.report(verdict="failed", summary="Not found: Table proj-1:crashes.shop_app"), "stuck")
        self.assertIn("Not found: Table", self.questions()[-1]["text"])
        self.sim.feed({"type": "question.answered", "question": self.questions()[-1]["id"], "actor": "you",
                       "body": {"by": "you", "option": "retry", "answer": "retry"}})
        self.assertEqual((self.sim.goal()["step"], self.jobs("fetch")[-1]["worker"]), ("fetch", "bug-files"))

    def test_the_analyst_still_judges_with_its_tools(self):
        self.start()
        self.report(CODE)
        self.assertEqual(self.report(numbers([bug("a", 60), bug("b", 50)])), "judge")
        job = self.jobs("judge")[-1]
        self.assertEqual((job["worker"], job["inputs"]["task"], job["inputs"]["source_tools"]), ("bug-analyst", "judge", ["mcp__crashes__read"]))
        self.assertEqual(self.report(NO_MARKS), "write", "nothing is merged, so nothing is counted")
        self.assertEqual(self.jobs("count"), [])

    def test_the_users_of_a_merged_bug_are_counted_before_the_rank(self):
        self.assertEqual(self.to_count(), "count")
        job = self.jobs("count")[-1]
        self.assertEqual((job["worker"], job["inputs"]), ("bug-files", {"task": "count", "release": "4.2.0", **TABLES, "groups": [["b", "a"]], KEY: DEFAULT}))
        self.assertEqual(self.report({"groups": [{"ids": ["a", "b"], "users": 100}]}), "write")
        card = self.sim.goal()["facts"]["card"]
        self.assertIn("1. [x] P1 Crash a: 100 users (1 %), 220 events. P1 by its share. 2 crashes with one cause, each user counted once: one total.", card)
        self.assertNotIn("between", card)
        self.assertEqual(self.sim.goal()["facts"]["seen"], {"a": {"band": 1, "users": 60}, "b": {"band": 1, "users": 50}, "c": {"band": 3, "users": 40}})
        self.assertEqual(self.jobs("write")[-1]["inputs"]["text"], card)

    def test_a_count_that_cannot_be_is_refused_once_and_then_it_is_the_owners(self):
        for data, why in (({"groups": [{"ids": ["a", "b"], "users": 59}]}, "60"), ({"groups": [{"ids": ["a", "b"], "users": 111}]}, "110"),
                          ({"groups": [{"ids": ["a", "b"], "users": "100"}]}, "whole number"), ({"groups": []}, "a, b"),
                          ({"groups": [{"ids": ["a", "c"], "users": 70}]}, "a, b"), ({}, "a, b")):
            with self.subTest(data):
                self.to_count()
                self.assertEqual(self.report(data), "count", "once more")
                self.assertEqual(self.report(data), "stuck")
                self.assertIn(why, self.questions()[-1]["text"])
                self.assertNotIn("card", self.sim.goal()["facts"])

    def test_a_count_that_failed_is_tried_again_where_it_was(self):
        self.to_count()
        self.assertEqual(self.report(verdict="failed", summary="the query timed out"), "count")
        self.assertEqual(self.report(verdict="failed", summary="the query timed out"), "stuck")
        self.assertIn("the query timed out", self.questions()[-1]["text"])
        self.sim.feed({"type": "question.answered", "question": self.questions()[-1]["id"], "actor": "you",
                       "body": {"by": "you", "option": "retry", "answer": "retry"}})
        self.assertEqual(self.sim.goal()["step"], "count")
        self.assertEqual(self.report({"groups": [{"ids": ["b", "a"], "users": 110}]}), "write")
        self.assertIn("110 users (1.1 %)", self.sim.goal()["facts"]["card"])

    def over(self):
        """The script's report of a query that the vendor refused for the limit."""
        return self.report(REFUSED, verdict="failed", summary=f"The query would bill more than `{KEY}` under [pack.bug] allows, 5,000,000 bytes: it needs 20,971,520.")

    def retry(self):
        self.sim.feed({"type": "question.answered", "question": self.questions()[-1]["id"], "actor": "you",
                       "body": {"by": "you", "option": "retry", "answer": "retry"}})
        return self.sim.goal()["step"]

    def test_fetch_and_count_are_given_the_limit_the_owner_set_and_no_other_job_is(self):
        for text, limit in ((OWN, 5_000_000), (OWN.replace("5_000_000", "0"), 0), (BQ, DEFAULT)):
            with self.subTest(limit):
                self.assertEqual(self.to_count(text), "count")
                self.assertEqual([self.jobs(s)[-1]["inputs"][KEY] for s in ("fetch", "count")], [limit, limit])
                self.assertEqual([KEY in self.jobs(s)[-1]["inputs"] for s in ("locate", "judge")], [False, False])

    def test_with_the_analyst_as_the_source_no_job_is_given_a_limit(self):
        self.assertEqual(self.to_count(OWN.replace('source = "bigquery"\n', "")), "write")
        self.assertEqual([j["step"] for j in self.sim.store.list_jobs(goal="G-1") if KEY in j["inputs"]], [])

    def test_a_query_over_the_limit_is_the_owners_at_once_and_nothing_runs_again(self):
        self.start(OWN)
        self.report(CODE)
        self.assertEqual(self.over(), "stuck")
        self.assertEqual(len(self.jobs("fetch")), 1, "not once more: the same query with the same limit would be refused again")
        text = self.questions()[-1]["text"]
        for part in (KEY, "5,000,000", "20,971,520", "Try it again, or stop the review?"):
            self.assertIn(part, text)
        self.assertNotIn("twice", text)
        self.assertEqual(self.retry(), "fetch", "the owner's own try, after the key or the tables were changed")
        self.assertEqual([j["inputs"][KEY] for j in self.jobs("fetch")], [5_000_000, 5_000_000], "never with a higher limit")
        self.assertEqual(self.over(), "stuck", "and at once again")
        self.assertEqual(len(self.jobs("fetch")), 2)
        self.assertEqual(self.retry(), "fetch")
        self.assertEqual(self.report(numbers([bug("a", 60), bug("b", 50)])), "judge", "and it goes on when the query is let through")

    def test_a_count_over_the_limit_is_the_owners_at_once_too(self):
        self.to_count(OWN)
        self.assertEqual(self.over(), "stuck")
        self.assertEqual(len(self.jobs("count")), 1)
        text = self.questions()[-1]["text"]
        for part in (KEY, "5,000,000", "Counting the users of the merged bugs did not work."):
            self.assertIn(part, text)
        self.assertNotIn("card", self.sim.goal()["facts"])
        self.assertEqual(self.retry(), "count")
        self.assertEqual(self.report({"groups": [{"ids": ["b", "a"], "users": 100}]}), "write")

    def test_only_the_limit_ends_the_tries_early(self):
        self.start(OWN)
        self.report(CODE)
        self.assertEqual(self.report({"over_limit": None, "note": "x"}, verdict="failed", summary="the query timed out"), "fetch", "once more, as before")
        self.assertEqual(self.over(), "stuck")
        self.assertEqual(len(self.jobs("fetch")), 2)
        self.assertIn("did not work, twice", self.questions()[-1]["text"])

    def test_with_the_analyst_as_the_source_nothing_is_counted(self):
        for source in ("", 'source = "mcp"\n'):
            with self.subTest(source):
                self.assertEqual(self.to_count(BQ.replace('source = "bigquery"\n', source)), "write")
                self.assertEqual((self.jobs("fetch")[-1]["worker"], self.jobs("fetch")[-1]["inputs"]["role"], self.jobs("count")), ("bug-analyst", "analyst", []))
                self.assertIn("between 60 and 110 users", self.sim.goal()["facts"]["card"])

    def test_a_repo_without_its_export_starts_no_review_and_the_owner_is_told_what_to_set(self):
        self.start(BQ.replace(EXPORT, ""))
        self.assertEqual((self.sim.goal()["state"], self.sim.store.list_jobs(goal="G-1")), ("dropped", []))
        text = [e for e in self.sim.store.goal_view("G-1", []).effects if e["kind"] == "telegram.send"][-1]["payload"]["text"]
        for part in ("export", "crashes", "sessions", "shop"):
            self.assertIn(part, text)


def at(day, hour=0):
    return f"2026-03-{day:02d}T{hour:02d}:00:00Z"


class DailyTest(unittest.TestCase):
    """The trigger that notices a new release in the export, and the reviews it starts on each of its first 7 days."""

    def setUp(self):
        self.store = Store.open(":memory:")
        self.addCleanup(self.store.close)
        self.calls, self.releases, self.now, self.fails = [], {"proj-1.crashes.shop_app": ["4.1.0", "4.2.0"]}, at(1), ""

    def watch(self, text=DAILY):
        conf = parse_config(f"[packs]\npaths = {json.dumps([CORE_PACK, PACK, JIRA])}\n{text}", "/nowhere", "/nowhere/home.toml")
        self.reg = load(text, packs=(CORE_PACK, PACK, JIRA))
        ctx = Ctx(conf, self.store, clock=lambda: self.now, runner=self.bq)
        self.runner = TriggerRunner(self.store, self.reg, ctx, clock=lambda: self.now)
        self.slot = next(s for s in self.runner.slots if s.name == "releases")

    def bq(self, argv, **kw):
        self.calls.append(argv)
        if self.fails:
            return subprocess.CompletedProcess(argv, 1, "", self.fails)
        table = next(t for t in self.releases if f"`{t}`" in argv[-1])
        return subprocess.CompletedProcess(argv, 0, json.dumps([{"release": r} for r in self.releases[table]]), "")

    def poll(self, now=None):
        """What the trigger said at that time: `(repo, release, day)` of each new event."""
        self.now = now or self.now
        after = self.store.last_seq()
        self.runner.poll(self.slot, self.now)
        return [(e.body["repo"], e.body["release"], e.body["day"]) for e in self.store.events(after=after) if e.type == "bug.release.day"]

    def test_it_is_a_trigger_of_the_pack_that_asks_once_an_hour(self):
        self.watch()
        self.assertEqual((self.slot.pack, self.slot.interval_s, self.slot.load_error), ("bug", 3600.0, None))

    def test_without_the_schedule_nothing_is_asked(self):
        for text in (BQ, SHOP, ""):
            with self.subTest(text):
                self.watch(text)
                self.assertEqual((self.poll(), self.calls), ([], []))
                self.assertEqual(self.store.cursor_get("trigger:bug:releases")["fails"], 0)

    def test_what_is_there_at_the_first_look_starts_nothing(self):
        self.watch()
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.poll(at(2)), [])
        first, later = self.calls
        self.assertEqual(first[:6], ["bq", "--quiet", "--headless", "--format=json", "--project_id=proj-1", "query"])
        self.assertIn("--parameter=days:INT64:3650", first, "the first look takes every release the export has")
        self.assertIn("--parameter=days:INT64:3", later)
        self.assertIn("'FATAL'", first[-1])

    def test_a_new_release_gets_a_review_on_each_of_its_first_seven_days(self):
        self.watch()
        self.poll()
        self.releases["proj-1.crashes.shop_app"].append("4.3.0")
        self.assertEqual(self.poll(at(3, 10)), [("shop", "4.3.0", 1)], "at once, when it is noticed")
        self.assertEqual(self.poll(at(3, 11)), [], "once a day")
        self.assertEqual(self.poll(at(4, 9)), [], "a day is 24 hours from when it was noticed")
        said = [self.poll(at(3 + n, 10)) for n in range(1, 9)]
        self.assertEqual(said, [[("shop", "4.3.0", n)] for n in range(2, 8)] + [[], []], "day 2 to day 7, and then no more")
        e = self.store.event_by_key("bug:release:shop:4.3.0:2")
        self.assertEqual((e.type, e.body, e.source), ("bug.release.day", {"repo": "shop", "release": "4.3.0", "day": 2, "since": at(3, 10)}, "trigger:releases"))

    def test_a_release_already_seen_starts_no_second_series(self):
        self.watch()
        self.poll()
        self.releases["proj-1.crashes.shop_app"] = ["4.3.0"]
        self.assertEqual(self.poll(at(2)), [("shop", "4.3.0", 1)])
        self.releases["proj-1.crashes.shop_app"] = []
        self.assertEqual(self.poll(at(12)), [], "its week is over, and it has no crash these days")
        self.releases["proj-1.crashes.shop_app"] = ["4.3.0", "4.1.0", "4.2.0"]
        self.assertEqual(self.poll(at(20)), [], "there again: it was seen before, and so were those of the first look")
        self.watch()
        self.assertEqual(self.poll(at(21)), [], "after a restart it still knows them")

    def test_days_the_core_was_down_are_not_made_up_for(self):
        self.watch()
        self.poll()
        self.releases["proj-1.crashes.shop_app"].append("4.3.0")
        self.assertEqual(self.poll(at(3)), [("shop", "4.3.0", 1)])
        self.assertEqual(self.poll(at(7, 5)), [("shop", "4.3.0", 5)])

    def test_each_repo_with_an_export_is_asked_and_one_without_is_not(self):
        more = ('[[pack.bug.repos]]\nname = "docs"\npath = "/work/docs"\n'
                '[[pack.bug.repos]]\nname = "till"\npath = "/work/till"\nexport = { crashes = "proj-2.crashes.till", sessions = "proj-2.sessions.till" }\n')
        self.releases["proj-2.crashes.till"] = ["1.0"]
        self.watch(DAILY + more)
        self.assertEqual(self.poll(), [])
        self.assertEqual([a[4] for a in self.calls], ["--project_id=proj-1", "--project_id=proj-2"])
        self.releases["proj-2.crashes.till"] = ["1.0", "1.1"]
        self.releases["proj-1.crashes.shop_app"].append("1.1")
        self.assertEqual(sorted(self.poll(at(2))), [("shop", "1.1", 1), ("till", "1.1", 1)])

    def test_a_repo_that_gets_its_export_later_starts_nothing_for_what_is_there(self):
        self.watch(DAILY.replace(EXPORT, ""))
        self.assertEqual((self.poll(), self.calls), ([], []))
        self.watch()
        self.assertEqual(self.poll(at(2)), [])
        self.assertIn("--parameter=days:INT64:3650", self.calls[-1])

    def test_a_command_that_fails_is_a_failed_poll_and_nothing_is_forgotten(self):
        self.watch()
        self.poll()
        self.releases["proj-1.crashes.shop_app"].append("4.3.0")
        self.fails = "Access Denied: Table proj-1:crashes.shop_app"
        with self.assertLogs("roci.triggers", "WARNING"):
            self.assertEqual(self.poll(at(2)), [])
        row = self.store.cursor_get("trigger:bug:releases")
        self.assertEqual(row["fails"], 1)
        self.assertIn("Access Denied", row["last_error"])
        self.fails = ""
        self.assertEqual(self.poll(at(2, 1)), [("shop", "4.3.0", 1)])

    def test_the_query_of_the_trigger_carries_the_limit(self):
        own = DAILY.replace("[pack.bug]\n", "[pack.bug]\nmax_bytes_billed = 5_000_000\n")
        for text, flags in ((DAILY, [f"--maximum_bytes_billed={DEFAULT}"]), (own, ["--maximum_bytes_billed=5000000"]), (own.replace("5_000_000", "0"), [])):
            with self.subTest(flags):
                self.calls.clear()
                self.watch(text)
                self.poll()
                self.poll(at(2))
                self.assertEqual(limits(self.calls), [flags, flags], "the first look, which reads every day the export has, and each later one")

    def test_a_query_over_the_limit_is_a_failed_poll_that_names_the_key_and_no_poll_asks_for_more(self):
        self.watch(DAILY.replace("[pack.bug]\n", "[pack.bug]\nmax_bytes_billed = 5_000_000\n"))
        self.poll()
        self.releases["proj-1.crashes.shop_app"].append("4.3.0")
        self.fails = OVER
        for hour in (0, 1):
            with self.assertLogs("roci.triggers", "WARNING"):
                self.assertEqual(self.poll(at(2, hour)), [])
        row = self.store.cursor_get("trigger:bug:releases")
        self.assertEqual(row["fails"], 2)
        for part in (KEY, "[pack.bug]", "5,000,000", "20,971,520"):
            self.assertIn(part, row["last_error"])
        self.assertEqual(limits(self.calls), [["--maximum_bytes_billed=5000000"]] * 3, "each poll asks the same once, never with a higher limit")
        self.fails = ""
        self.assertEqual(self.poll(at(2, 2)), [("shop", "4.3.0", 1)], "nothing is forgotten")

    def test_each_day_starts_a_review_of_that_release_also_while_an_earlier_one_is_open(self):
        self.watch()
        events = OE.OnEvent(self.store, self.reg, clock=lambda: self.now)
        events.run(self.now)
        self.poll()
        self.releases["proj-1.crashes.shop_app"].append("4.3.0")
        self.poll(at(3))
        self.assertEqual(events.run(self.now), 1)
        self.poll(at(3, 5))
        self.assertEqual(events.run(self.now), 0, "one review a day")
        self.poll(at(4))
        self.assertEqual(events.run(self.now), 1)
        goals = self.store.list_goals(kind="release-review")
        self.assertEqual([(g["inputs"], g["state"]) for g in goals], [({"repo": "shop", "release": "4.3.0"}, "open")] * 2)
        self.assertEqual(sorted(g["title"] for g in goals), ["Release 4.3.0 of shop, day 1", "Release 4.3.0 of shop, day 2"])
        self.assertEqual(sorted(g["links"]["subject"] for g in goals), ["bug-release:shop:4.3.0:1", "bug-release:shop:4.3.0:2"])

    def test_a_started_review_is_an_ordinary_one(self):
        self.watch()
        events = OE.OnEvent(self.store, self.reg, clock=lambda: self.now)
        events.run(self.now)
        self.store.record(Event("bug.release.day", {"repo": "shop", "release": "4.3.0", "day": 3, "since": at(1)}, source="trigger:releases",
                                key="bug:release:shop:4.3.0:3", ts=self.now))
        self.assertEqual(events.run(self.now), 1)
        [g] = self.store.list_goals(kind="release-review")
        self.assertEqual((g["workflow"], g["step"]), ("release-review", "locate"))


if __name__ == "__main__":
    unittest.main()
