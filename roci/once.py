"""What was already said, by key: for a log line that would come back on every pass.

A key is what the line is about (a job, a session, a worker, a part of a pass). Whoever says something also
forgets it: `forget(key)` when the condition ended, or `keep(keys)` with those that can still say something,
once a pass. So nothing here grows for the life of the process. It only answers "was this said?"; the caller
logs. The methods copy before they loop, so a call from another thread breaks nothing.
"""

from __future__ import annotations


class Once:
    def __init__(self):
        self._said: dict = {}       # key -> what was said about it

    def first(self, key, what="", most: int | None = None) -> bool:
        """True the first time `what` is said about `key`; with `most`, for that many different ones at most."""
        said = self._said.setdefault(key, set())
        if what in said or (most is not None and len(said) >= most):
            return False
        said.add(what)
        return True

    def changed(self, key, what) -> bool:
        """True when `what` is not the last thing said about `key`."""
        if self._said.get(key) == {what}:
            return False
        self._said[key] = {what}
        return True

    def has(self, key, what="") -> bool:
        return what in self._said.get(key, ())

    def anywhere(self, what) -> bool:
        """Whether `what` was said about any key."""
        return any(what in said for said in list(self._said.values()))

    def forget(self, key) -> None:
        self._said.pop(key, None)

    def keep(self, keys) -> None:
        """Forget every key that is not in `keys`."""
        for key in list(self._said):
            if key not in keys:
                self._said.pop(key, None)

    def keys(self) -> list:
        return list(self._said)
