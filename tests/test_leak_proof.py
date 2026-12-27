"""Proof only, never merge: both tests pass, and both leak."""

import socket
import unittest

from roci.store import Store


class LeakProof(unittest.TestCase):
    def test_forgets_a_store(self):
        self.assertEqual(Store.open(":memory:").list_goals(), [])

    def test_forgets_a_socket(self):
        self.assertGreater(socket.socket().fileno(), 0)
