"""Stopping on SIGTERM and SIGINT, for the core (`roci/daemon.py`) and the runner."""

from __future__ import annotations

import contextlib
import queue
import signal
import threading


@contextlib.contextmanager
def on_stop_signal(act):
    """Within this block (entered in the main thread) SIGTERM and SIGINT call `act(signum)` in a
    small thread. A signal that came before the block ends has been acted on when it has ended.

    A handler runs in the main thread, between any two steps of it. There `event.set()` can wait for
    ever for the lock that `event.wait()` holds, and a log call can raise inside another one.
    `SimpleQueue.put` is safe in a handler; the thread does the rest."""
    signals = queue.SimpleQueue()

    def run():
        for signum in iter(signals.get, None):
            act(signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda signum, _frame: signals.put(signum))
    thread = threading.Thread(target=run, name="roci-signals", daemon=True)
    thread.start()
    try:
        yield
    finally:
        signals.put(None)
        thread.join()
