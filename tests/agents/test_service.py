"""The agent service in its threads and inside the daemon."""

import time
import unittest

from roci.agents import create_service
from roci.agents.service import FD_KV, SAID_KV, AgentService
from roci.config import parse_config
from roci.daemon import Daemon
from roci.model import Event

from ._util import World


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def done_with_the_queue(test, svc):
    """Wait until the front-door thread took every queued turn, then stop the threads. A turn it had
    begun ends first, so the counts after this are final."""
    test.assertTrue(wait_for(svc._fd.empty))
    threads = list(svc._threads)
    svc.stop()
    test.assertEqual([t.name for t in threads if t.is_alive()], [])


class ThreadTest(unittest.TestCase):
    def test_threads_route_replies_and_run_front_door_turns(self):
        w = World(self)
        gid = w.goal(topic="a")
        jid = w.store.list_jobs(goal=gid)[0]["id"]
        w.run_job(jid)
        svc = AgentService(w.store, w.reg, w.config, turns=w.turns, clock=w.clock, interval_s=0.02)
        svc.start()
        self.addCleanup(svc.stop)
        self.assertEqual(int(w.store.kv_get(SAID_KV)), w.store.last_seq(), "a first start skips old messages")
        w.say("more detail", reply_to=jid)
        self.assertTrue(wait_for(lambda: w.store.inbox(jid)))
        w.claude.add({"actions": [{"type": "reply", "text": "ok"}]})
        w.say("how is it going?")
        self.assertTrue(wait_for(lambda: w.store.list_effects(kind="telegram.send")))
        self.assertTrue(wait_for(lambda: w.store.kv_keys(FD_KV) == []))
        self.assertEqual(len(w.claude.calls), 1)

    def test_a_queued_front_door_turn_survives_a_restart(self):
        w = World(self)
        w.store.kv_set(SAID_KV, 0)
        said = w.say("hello")
        w.svc.route_said(w.clock(), enqueue=lambda item: None)
        self.assertEqual(w.store.kv_keys(FD_KV), [f"{FD_KV}{said.seq}"])
        w.claude.add({"actions": [{"type": "reply", "text": "hi"}]})
        svc = AgentService(w.store, w.reg, w.config, turns=w.turns, clock=w.clock, interval_s=0.02)
        svc.start()
        self.addCleanup(svc.stop)
        self.assertTrue(wait_for(lambda: w.store.list_effects(kind="telegram.send")))
        self.assertEqual(len(w.claude.calls), 1)


    def test_cursor_moves_with_the_queued_turn(self):
        w = World(self)
        w.store.kv_set(SAID_KV, 0)
        said = w.say("hello")
        seen = []

        def crash(item):
            # The router dies right after queueing, before its own cursor write.
            seen.append((int(w.store.kv_get(SAID_KV)), w.store.kv_keys(FD_KV)))
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            w.svc.handle_said(said, w.clock(), enqueue=crash)
        self.assertEqual(seen, [(said.seq, [f"{FD_KV}{said.seq}"])])
        w.claude.add({"actions": [{"type": "reply", "text": "hi"}]})
        svc = AgentService(w.store, w.reg, w.config, turns=w.turns, clock=w.clock, interval_s=0.02)
        svc.start()
        self.addCleanup(svc.stop)
        self.assertTrue(wait_for(lambda: w.store.list_effects(kind="telegram.send")))
        self.assertTrue(wait_for(lambda: w.store.kv_keys(FD_KV) == []))
        svc.stop()
        # Nothing is left that could start a second turn: no message to route, no stored turn and
        # nothing on the queue.
        self.assertEqual(svc.route_said(w.clock(), enqueue=self.fail), 0)
        self.assertEqual(svc.pending_frontdoor(), [])
        self.assertTrue(svc._fd.empty())
        self.assertEqual(len(w.claude.calls), 1, "one turn for one message after a restart")
        self.assertEqual(len(w.turns_of("frontdoor")), 1)

    def test_a_put_that_lands_after_the_loop_read_the_store_starts_no_second_turn(self):
        # The router stores the queued turn, then puts it on the queue. In between, the
        # front-door thread's queue read times out and it finds the turn in the store.
        w = World(self)
        w.claude.add({"actions": [{"type": "reply", "text": "hi"}]})
        svc = AgentService(w.store, w.reg, w.config, turns=w.turns, clock=w.clock, interval_s=0.02)
        put, held = svc._fd.put, []
        svc._fd.put = held.append  # the router's put is held back
        svc.start()
        self.addCleanup(svc.stop)
        said = w.say("hello")
        # The key is stored before the put, so "held and no key" means the turn from the store ran.
        self.assertTrue(wait_for(lambda: held and w.store.kv_keys(FD_KV) == []))
        self.assertEqual([seq for seq, _replied in held], [said.seq])
        self.assertEqual(len(w.claude.calls), 1)
        put(held[0])  # now the put lands
        done_with_the_queue(self, svc)
        self.assertEqual(len(w.claude.calls), 1, "one turn for one message")
        self.assertEqual(len(w.turns_of("frontdoor")), 1)
        self.assertEqual(len(w.store.list_effects(kind="telegram.send")), 1)

    def test_a_turn_queued_twice_by_a_stop_and_a_start_runs_once(self):
        # The service stops with the turn still on its queue; the next start queues it again from
        # the store.
        w = World(self)
        w.store.kv_set(SAID_KV, 0)
        said = w.say("hello")
        w.claude.add({"actions": [{"type": "reply", "text": "hi"}]})
        svc = AgentService(w.store, w.reg, w.config, turns=w.turns, clock=w.clock, interval_s=0.02)
        self.assertEqual(svc.route_said(w.clock()), 1)
        self.assertEqual(w.store.kv_keys(FD_KV), [f"{FD_KV}{said.seq}"])
        self.assertEqual(svc._fd.qsize(), 1)
        svc.start()
        self.addCleanup(svc.stop)
        self.assertTrue(wait_for(lambda: w.store.kv_keys(FD_KV) == []))
        done_with_the_queue(self, svc)
        self.assertEqual(len(w.claude.calls), 1, "one turn for one message")
        self.assertEqual(len(w.turns_of("frontdoor")), 1)
        self.assertEqual(len(w.store.list_effects(kind="telegram.send")), 1)


class DaemonTest(unittest.TestCase):
    def test_daemon_loads_the_service(self):
        w = World(self)
        # The service builds a real TurnRunner here: point it at a program that does not exist, so
        # no turn can ever reach a real agent, and switch the stall trigger off.
        cfg = parse_config(f'machine = "test"\nstate_dir = "{w.config.state_dir}"\n[api]\nport = 0\n'
                           '[agents]\nclaude_bin = "/nonexistent/roci-test-claude"\nstall_hours = 0\n')
        d = Daemon(cfg, registry=w.reg, store=w.store, service_modules=("roci.agents",), factories=[])
        d.start()
        try:
            svcs = [s for s in d.services if isinstance(s, AgentService)]
            self.assertEqual(len(svcs), 1)
            gid = w.goal(topic="a")
            jid = w.store.list_jobs(goal=gid)[0]["id"]
            # A lease past the daemon's real clock, so the job stays live while the reply routes.
            w.ev("job.leased", {"runner": "r1", "until": "2099-01-01T00:00:00Z"}, job=jid)
            w.ev("job.started", {"session": None}, job=jid)
            w.store.record(Event("you.said", {"text": "hi", "via": "cli", "reply_to": jid}, source="cli",
                                 actor="owner"))
            self.assertTrue(wait_for(lambda: w.store.inbox(jid)))
            self.assertEqual(w.store.inbox(jid)[0]["text"], "Owner (via Roci): hi")
            self.assertEqual(svcs[0].turns.settings.claude_bin, "/nonexistent/roci-test-claude")
        finally:
            d.stop()
        # Any turn that did run (a stall or manager call) failed on the missing program.
        for e in w.store.events(type="agent.turn"):
            self.assertIn("/nonexistent/roci-test-claude", e.body.get("error", ""))

    def test_create_service(self):
        class D:
            pass
        w = World(self)
        d = D()
        d.store, d.registry, d.config, d.clock = w.store, w.reg, w.config, w.clock
        d.log = __import__("logging").getLogger("roci.agents.test")
        d.loop = type("L", (), {"wake": lambda self: None})()
        d.effects = type("Effects", (), {"describe": lambda self, effect, *, refresh=False: {}})()
        svc = create_service(d)
        self.assertIsInstance(svc, AgentService)
        self.assertEqual(svc.owner_name, "Pat")


if __name__ == "__main__":
    unittest.main()
