"""The effect worker: dry runs, live sends, taps, refused cli approval, retries."""

import unittest

from roci.engine.core import Core, apply, goal_created_event
from roci.model import Event, RequestEffect
from roci.runtime.ctx import Ctx
from roci.runtime.effects import EffectError, EffectWorker, retry_ready

from ._util import CORE_PACK, SAMPLE, T0, Clock, config, registry, store


class FakeEffect:
    kind = "note.send"

    def __init__(self, fail=None):
        self.sent, self.described, self.fail = [], [], list(fail or [])

    def describe(self, payload, ctx):
        self.described.append(payload)
        return {"target": "the log", "draft": payload.get("text", "")}

    def send(self, payload, ctx):
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append((payload, ctx.effect["key"]))
        return {"ok": True}


class EffectTest(unittest.TestCase):
    def setUp(self):
        self.reg = registry(SAMPLE)
        self.store = store(self)
        self.clock = Clock(T0)
        g = self.store.record(goal_created_event(self.reg, "sample", "demo", inputs={"count": 1, "parts": ["a"]},
                                                 ts=T0))
        self.gid = g.goal
        self.fake = FakeEffect()

    def worker(self, live=()):
        cfg = config("[effects]\nlive = [%s]\n" % ", ".join(f'"{k}"' for k in live))
        w = EffectWorker(self.store, self.reg, cfg, Ctx(cfg, self.store, clock=self.clock), clock=self.clock)
        w.register_effect("note.send", self.fake)
        return w

    def request(self, kind="note.send", key="k1", policy=None, text="hello"):
        apply(self.store, [RequestEffect(key=key, goal=self.gid, kind=kind, payload={"text": text}, policy=policy)],
              self.clock(), self.reg)
        return self.store.effect_by_key(key)

    def test_a_failure_keeps_what_was_done_before_it(self):
        for key, result, want in (("k1", {"created": ["A-1"]}, {"error": "half way", "result": {"created": ["A-1"]}}),
                                  ("k2", None, {"error": "half way"})):
            e = self.request(key=key, policy="tap")
            self.store.append(self.tap(e))
            self.fake.fail = [EffectError("half way", result=result)]
            self.worker(live=["note.send"]).process()
            self.assertEqual(self.store.get_effect(e["id"])["result"], want)
            self.assertEqual("result" in self.store.events(type="effect.failed")[-1].body, result is not None)
        before = {e["id"]: e for e in self.store.list_effects()}
        self.store.rebuild()
        self.assertEqual({e["id"]: e for e in self.store.list_effects()}, before)

    def tap(self, e):
        return Event("effect.approved", {"effect": e["id"], "via": "board"}, actor="you", source="board", goal=self.gid)

    def test_kind_not_live_is_a_dry_run_and_send_is_never_called(self):
        e = self.request(kind="telegram.send")          # auto, built in, not in live
        self.assertEqual(e["state"], "pending")
        w = self.worker(live=())
        w.register_effect("telegram.send", self.fake)
        self.assertEqual(w.process(), [(e["id"], "dry_run")])
        e = self.store.get_effect(e["id"])
        self.assertEqual(e["state"], "sent")
        self.assertTrue(e["result"]["dry_run"])
        self.assertEqual(self.fake.sent, [])
        [sent] = self.store.events(type="effect.sent")
        self.assertIs(sent.body["dry_run"], True)

    def test_pause_holds_pending_effects_until_resumed(self):
        e = self.request(kind="telegram.send")
        w = self.worker(live=("telegram.send",))
        w.register_effect("telegram.send", self.fake)
        for scope in ("all", "sample", self.gid):
            self.store.append({"type": "core.paused", "source": "test", "body": {"scope": scope}})
            self.assertEqual(w.process(), [(e["id"], "paused")])
            self.assertEqual(self.store.get_effect(e["id"])["state"], "pending")
            self.store.append({"type": "core.resumed", "source": "test", "body": {"scope": scope}})
        self.assertEqual(self.fake.sent, [])
        self.assertEqual(w.process(), [(e["id"], "sent")])

    def test_live_auto_kind_is_sent(self):
        e = self.request(kind="telegram.send")
        w = self.worker(live=("telegram.send",))
        w.register_effect("telegram.send", self.fake)
        self.assertEqual(w.process(), [(e["id"], "sent")])
        self.assertEqual(self.fake.sent, [({"text": "hello"}, "k1")])
        self.assertIs(self.store.get_effect(e["id"])["result"]["dry_run"], False)
        self.assertEqual(w.process(), [])

    def test_tap_effect_waits_and_is_described(self):
        e = self.request()                                     # note.send is tap in the sample pack
        self.assertEqual(e["state"], "waiting_tap")
        self.assertEqual(self.store.get_goal(self.gid)["state"], "waiting_you")
        w = self.worker(live=("note.send",))
        self.assertEqual(w.process(), [])
        self.assertEqual(self.fake.sent, [])
        self.assertEqual(w.describe(e["id"]), {"target": "the log", "draft": "hello"})
        self.assertEqual(len(self.fake.described), 1)          # cached after the first pass
        w.describe(e["id"])
        self.assertEqual(len(self.fake.described), 1)

    def test_a_payload_the_adapter_refuses_is_described_as_broken_not_as_json(self):
        e = self.request()
        def bad(payload, ctx):
            raise EffectError("ticket 2 needs `team` and `title`", retryable=False)
        self.fake.describe = bad
        d = self.worker(live=("note.send",)).describe(e["id"])
        self.assertEqual(d["broken"], "ticket 2 needs `team` and `title`")
        self.assertEqual(d["draft"], "")

    def test_self_fix_status_tracks_queued_running_and_ended_fixes(self):
        import json
        from roci.model import Event
        from roci.runtime.effects import self_fix_status
        gid = self.gid
        self.assertIsNone(self_fix_status(self.store, gid))
        ev = self.store.record(Event("roci.bug.suspected", {"goal": gid, "subject": f"self-fix:{gid}"},
                                     ts="2026-01-01T12:00:00Z", source="test"))
        self.store.kv_set("on_event:defer", json.dumps([["p", "self-fix", ev.seq, "2026-01-01T12:00:00Z"]]))
        self.assertEqual(self_fix_status(self.store, gid), {"status": "queued"})
        fix = self.store.record(Event("goal.created", {
            "kind": "fix", "workflow": "sample", "pack": "sample", "title": "Fix card",
            "inputs": {"stuck": gid}, "links": {"subject": f"self-fix:{gid}"}, "step": "run",
        }, ts="2026-01-01T12:01:00Z", source="core")).goal
        self.assertEqual(self_fix_status(self.store, gid)["status"], "running")
        self.assertEqual(self_fix_status(self.store, gid)["id"], fix)
        self.store.kv_set("on_event:defer", None)
        self.store.record(Event("goal.state", {"state": "dropped", "reason": "failed"}, goal=fix,
                                ts="2026-01-01T12:05:00Z", source="core"))
        ended = self_fix_status(self.store, gid, since="2026-01-01T12:00:00Z")
        self.assertEqual((ended["status"], ended["id"], ended["state"]), ("ended", fix, "dropped"))
        self.assertIsNone(self_fix_status(self.store, gid, since="2026-01-01T12:02:00Z"))

    def test_why_and_preview_survive_the_describe_cache(self):
        e = self.request()
        expected = {"target": "t", "draft": "d", "why": "Why: because", "preview": "Visible before details"}
        self.fake.describe = lambda payload, ctx: expected
        self.assertEqual(self.worker(live=("note.send",)).describe(e["id"]), expected)
        self.assertEqual(self.worker(live=("note.send",)).describe(e["id"]), expected)

    def test_a_start_rebuilds_an_open_taps_cached_description(self):
        e = self.request()
        self.store.kv_set("effect:describe:" + e["id"], '{"target": "note.send", "draft": "{\\"text\\": 1}"}')
        w = self.worker(live=("note.send",))
        w.process()
        self.assertEqual(w.describe(e["id"]), {"target": "the log", "draft": "hello"})
        w.process()
        self.assertEqual(len(self.fake.described), 1, "only the first pass rebuilds")

    def test_cli_approval_is_refused_and_nothing_is_sent(self):
        e = self.request()
        w = self.worker(live=("note.send",))
        tap = self.store.record({"type": "you.tapped", "source": "cli",
                                 "body": {"ref": e["id"], "option": "send", "via": "cli"}})
        self.assertIn("approved only via", tap.rejected)
        appr = self.store.record({"type": "effect.approved", "source": "cli",
                                  "body": {"effect": e["id"], "via": "cli"}})
        self.assertTrue(appr.rejected)
        self.assertEqual(self.store.get_effect(e["id"])["state"], "waiting_tap")
        self.assertEqual(w.process(), [])
        self.assertEqual(self.fake.sent, [])
        self.assertFalse(w.tap_approved(self.store.get_effect(e["id"])))

    def test_telegram_tap_approves_and_sends(self):
        e = self.request()
        w = self.worker(live=("note.send",))
        self.store.record({"type": "you.tapped", "source": "telegram",
                           "body": {"ref": e["id"], "option": "send", "via": "telegram"}})
        self.assertEqual(w.process(), [(e["id"], "sent")])
        self.assertEqual(len(self.fake.sent), 1)

    def test_skip_declines(self):
        e = self.request()
        w = self.worker(live=("note.send",))
        self.store.record({"type": "you.tapped", "source": "board", "body": {"ref": e["id"], "option": "skip", "via": "board"}})
        self.assertEqual(w.process(), [])
        self.assertEqual(self.store.get_effect(e["id"])["state"], "declined")

    def test_three_retries_then_failed(self):
        self.fake.fail = [EffectError("503", retryable=True) for _ in range(5)]
        e = self.request(kind="telegram.send")
        w = self.worker(live=("telegram.send",))
        w.register_effect("telegram.send", self.fake)
        outcomes = []
        for t in ("00:00:00", "00:00:10", "00:00:15", "00:01:15", "00:05:15", "00:10:00"):
            self.clock.now = f"2026-01-01T{t}Z"
            outcomes += [o for _, o in w.process()]
        self.assertEqual(outcomes, ["retry", "retry", "retry", "failed"])     # 00:00:10 was too early
        e = self.store.get_effect(e["id"])
        self.assertEqual((e["state"], e["attempts"]), ("failed", 4))
        self.assertEqual(len(self.store.events(type="effect.failed")), 4)

    def test_not_retryable_fails_at_once(self):
        self.fake.fail = [EffectError("400 bad chat", retryable=False)]
        e = self.request(kind="telegram.send")
        w = self.worker(live=("telegram.send",))
        w.register_effect("telegram.send", self.fake)
        self.assertEqual(w.process(), [(e["id"], "failed")])
        self.assertEqual(self.store.get_effect(e["id"])["state"], "failed")

    def test_live_kind_without_implementation_fails(self):
        e = self.request(kind="herdr.space")
        w = self.worker(live=("herdr.space",))
        self.assertEqual(w.process(), [(e["id"], "failed")])
        self.assertIn("no implementation", self.store.get_effect(e["id"])["result"]["error"])

    def test_pack_class_is_loaded_when_not_registered(self):
        e = self.request()
        cfg = config('[effects]\nlive = ["note.send"]\n')
        w = EffectWorker(self.store, self.reg, cfg, Ctx(cfg, self.store, clock=self.clock), clock=self.clock)
        self.assertEqual(w.describe(e["id"])["target"], "the test log")
        self.store.record({"type": "you.tapped", "source": "telegram", "body": {"ref": e["id"], "option": "yes", "via": "telegram"}})
        self.assertEqual(w.process(), [(e["id"], "sent")])
        self.assertEqual(self.store.get_effect(e["id"])["result"]["result"], {"noted": True})

    def test_retry_ready_is_pure(self):
        self.assertTrue(retry_ready({"attempts": 0}, T0))
        self.assertFalse(retry_ready({"attempts": 1, "updated": T0}, "2026-01-01T00:00:14Z"))
        self.assertTrue(retry_ready({"attempts": 1, "updated": T0}, "2026-01-01T00:00:15Z"))

    def test_effect_step_finishes_after_a_dry_run(self):
        reg = registry(SAMPLE, CORE_PACK)
        st = store(self)
        core = Core(st, reg)
        gid = st.record(goal_created_event(reg, "brief", "brief", ts=T0)).goal
        core.step(T0)
        [job] = st.list_jobs(goal=gid)
        for t, b in (("job.leased", {"runner": "r", "until": "2026-01-01T00:01:30Z"}),
                     ("job.started", {"session": "S-1"}),
                     ("job.result", {"verdict": "ok", "summary": "Finished: one thing."})):
            st.append({"type": t, "job": job["id"], "body": b, "source": "test", "ts": T0})
        core.step(T0)
        cfg = config("")
        EffectWorker(st, reg, cfg, Ctx(cfg, st, clock=self.clock), clock=self.clock).process(T0)
        core.step(T0)
        g = st.get_goal(gid)
        self.assertEqual((g["state"], g["step"]), ("done", "end.done"))
        [e] = st.list_effects(goal=gid)
        self.assertTrue(e["result"]["dry_run"])


if __name__ == "__main__":
    unittest.main()
