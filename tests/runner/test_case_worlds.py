"""`Worlds.case` in `_util.py`: each case of a loop has a world of its own, also after one that fails."""

import unittest

from ._util import RunnerCase


class CaseTest(unittest.TestCase):
    def run_cases(self, body):
        """`body(test, n)` in three cases of one test. Returns the result and the store of each case."""
        stores = []

        class Loop(RunnerCase):
            def test(self):
                for n in range(3):
                    with self.case(n=n):
                        stores.append(self.store)
                        body(self, n)
                self.after = vars(self).keys() & {"store", "runner", "mine"}

        loop, result = Loop("test"), unittest.TestResult()
        loop.run(result)
        self.assertEqual(loop.after, set(), "nothing of a closed world is left on the test")
        return result, stores

    def test_each_case_has_a_new_world_that_is_closed_when_it_ends(self):
        def body(test, n):
            self.assertEqual((test.store.events(), hasattr(test, "mine")), ([], False))
            for old in stores_seen:
                with self.assertRaises(Exception):
                    old.events()
            test.goal()
            test.mine = n
            stores_seen.append(test.store)
        stores_seen = []
        result, stores = self.run_cases(body)
        self.assertEqual((result.errors, result.failures), ([], []))
        self.assertEqual(len({id(s) for s in stores}), 3)

    def test_a_case_that_fails_is_reported_and_leaves_nothing_to_the_next(self):
        def body(test, n):
            self.assertEqual(test.store.events(), [])
            test.goal()
            if n == 0:
                test.fail("the first")
            if n == 1:
                raise ValueError("the second")
        result, stores = self.run_cases(body)
        self.assertEqual([len(result.failures), len(result.errors), len(stores)], [1, 1, 3])
        self.assertIn("(n=0)", str(result.failures[0][0]))
        self.assertIn("(n=1)", str(result.errors[0][0]))


if __name__ == "__main__":
    unittest.main()
