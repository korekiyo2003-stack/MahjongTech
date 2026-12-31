"""Offline monitor checks. No window, relay, network or model is started."""
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / d) for d in ("consumer-runtime", "consumer-runtime/vendor", "relay")]
from backend.monitor import MonitorController, _input_guard


class RoundReceipts(unittest.TestCase):
    def setUp(self):
        c = self.c = object.__new__(MonitorController)
        c._lock = threading.RLock()
        c._verify_cond = threading.Condition(c._lock)
        c._feedback_events = []
        c._feedback_history = []
        c._active_anomalies = {}
        c._action_epoch = 10
        c._resync_lock = threading.Lock()
        c._relay_lost = c._force_resync_requested = c._game_closed = False
        c._resync_attempts = c._resync_due = 0
        c.config = SimpleNamespace(execution_mode="simulation")
        c.state_engine = SimpleNamespace(kyoku_active=True, game_started=True,
            hero_seat=0, hands=[["1m"] * 13], melds=[[]], last_event={})

    def test_authenticated_missing_start_retries_with_backoff(self):
        self.c.state_engine.kyoku_active = False
        self.c.state_engine.last_event = {"type": "start_game"}
        self.assertTrue(self.c._heartbeat(True)["need_resync"])
        self.assertFalse(self.c._heartbeat(True)["need_resync"])
        self.assertEqual(self.c._resync_attempts, 1)

    def test_hand_shapes(self):
        state = self.c.state_engine
        for size, melds, incomplete in ((1, 0, True), (13, 0, False), (14, 0, False),
                                        (10, 1, False), (11, 1, False), (12, 1, True)):
            with self.subTest(size=size, melds=melds):
                state.hands = [["1m"] * size]
                state.melds = [[object()] * melds]
                self.assertEqual(self.c._round_incomplete(), incomplete)
        state.hands = [["?"] * 10]
        self.assertTrue(self.c._heartbeat(True)["need_resync"])

    def test_terminal_gap_is_normal(self):
        self.c.state_engine.kyoku_active = False
        self.c.state_engine.last_event = {"type": "end_kyoku"}
        self.assertFalse(self.c._heartbeat(True)["need_resync"])

    def test_partial_replay_preserves_hand(self):
        msg = {"method": ".lq.ActionPrototype", "data": {"name": "ActionDealTile"}}
        result = self.c.resync_majsoul_messages([msg], state_only=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "missing_round_start")
        self.assertEqual(self.c.state_engine.hands, [["1m"] * 13])

    def outcome(self, tile, seq, when=1.1):
        self.c._feedback_events.append((when, seq, dict(type="dahai", actor=0, pai=tile)))
        return self.c._outcome({"action": "discard:8m", "pai": "8m"}, 10, 1., 0)

    def test_future_mismatch_not_assigned(self):
        self.assertEqual(self.outcome("4m", 11), ("unconfirmed", "context_closed"))

    def test_future_match_not_credited(self):
        self.assertEqual(self.outcome("8m", 11), ("unconfirmed", "context_closed"))

    def test_same_epoch_mismatch_visible(self):
        self.assertEqual(self.outcome("4m", 10), ("mismatch", "dahai:4m"))

    def test_matching_discard(self):
        self.assertEqual(self.outcome("8m", 10)[0], "confirmed")

    def test_event_before_click_ignored(self):
        self.assertEqual(self.outcome("4m", 10, .5)[0], "unconfirmed")

    def test_contiguous_reach_discard(self):
        self.c._feedback_events.append((1.01, 10, dict(type="reach", actor=0)))
        self.assertEqual(self.outcome("8m", 11)[0], "confirmed")

    def test_round_reset_rejects_late_report(self):
        self.c._active_anomalies.update(action_mismatch={}, click_unconfirmed={}, unrelated={})
        self.c._feedback_history.append({})
        self.c._reset_receipts(advancing=True)
        self.assertEqual(self.c._active_anomalies, {"unrelated": {}})
        with patch.object(_input_guard, "timing", {"epoch": 10}, create=True):
            self.c._publish_input_result("discard:8m", "mismatch", "dahai:4m")
        self.assertFalse(self.c._feedback_history)

    def test_warmup_profile(self):
        self.c.runtime = SimpleNamespace(profile="test")
        self.c.mortal_client = Mock()
        self.c._prewarm_local()
        self.c.mortal_client.prewarm_async.assert_not_called()
        self.c.runtime.profile = "default"
        self.c._prewarm_local()
        self.c.mortal_client.prewarm_async.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
