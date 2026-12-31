"""Offline policy tests. No monitor, windows, or network access."""
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "consumer-runtime"))
from backend import continuation as policy


class Quota(unittest.TestCase):
    def test_unlimited(self):
        for count in (0, 1, 100, 10**9):
            self.assertFalse(policy.reached(0, count))
        self.assertFalse(policy.reached(3, 2))
        self.assertTrue(policy.reached(3, 3))
        self.assertTrue(policy.reached(3, 4))

    def test_limit_change(self):
        state = dict(phase="max_games_reached", games_started=2, active=False)
        policy.update_limit(state, 1)
        self.assertEqual(state["phase"], "max_games_reached")
        policy.update_limit(state, 0)
        self.assertEqual(state["phase"], "idle")
        self.assertFalse(state["active"])
        self.assertEqual(state["games_started"], 2)

    def test_manual_stop(self):
        state = dict(phase="aborted", abort_reason="human_takeover", active=False)
        previous = state.copy()
        policy.update_limit(state, 0)
        self.assertEqual(state, previous)

    def test_retry(self):
        config = SimpleNamespace(auto_next_enabled=True, auto_next_max_games=1)
        self.assertFalse(policy.retry_enabled(config, "game_end"))
        config.auto_next_max_games = 0
        self.assertTrue(policy.retry_enabled(config, "game_end"))
        self.assertFalse(policy.retry_enabled(config, "vision_probe"))
        config.auto_next_enabled = False
        self.assertFalse(policy.retry_enabled(config, "game_end"))

    def test_invalid(self):
        for limit in (None, False, True, -1, "abc", 0.1, ""):
            with self.assertRaises(ValueError):
                policy.parse_limit(limit)
        self.assertEqual(policy.parse_limit("0"), 0)


if __name__ == "__main__":
    unittest.main()
