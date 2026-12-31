"""Offline HUD source separation and recovery tests. No window or listeners."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_runtime_recovery as isolated

setUpModule = isolated.setUpModule


class RoundSync(unittest.TestCase):
    def setUp(self):
        self.rt = isolated.rt
        self.enterContext(patch.object(self.rt, "execution_backend", "majsoul"))
        self.enterContext(patch.object(self.rt, "live_relay", None))
        self.enterContext(patch.object(self.rt, "majsoul_bridge_status", return_value={
            "proxy_alive": True, "game_window_detected": True, "relay_connected": True,
        }))
        self.status = dict(self.rt.monitor.get_status(), round_sync_pending=False)
        self.status["transport"] = {"phase": "online"}
        self.status["live_model"] = {"issue": None}
        self.enterContext(patch.object(self.rt.monitor, "get_status", return_value=self.status))

    def ingest(self, hand, melds=()):
        self.rt.ingest_live_hud(dict(table=dict(kyoku_active=True, hero_hand=hand,
            hero_melds=list(melds), scores=[22000, 27000, 26000, 25000]),
            decision_analysis=dict(best_action="1m"), risk_analysis=dict(shanten=1)))

    def check_empty(self, state):
        s = self.rt.snapshot()
        self.assertEqual(s["hud_link"]["state"], state)
        self.assertEqual(s["telemetry_source"], "live_relay")
        for field in ("scores", "ranks", "decision", "observation", "decision_analysis",
                      "risk_analysis", "coaching", "discard_efficiency", "to_act", "live_table"):
            self.assertFalse(s[field], field)

    def test_wait_for_first_table(self):
        self.check_empty("idle")

    def test_missing_round(self):
        for tiles in ([], ["2p"], ["?"]*13, ["2m"]*12 + ["?"]):
            with self.subTest(tiles=tiles):
                self.ingest(tiles)
                self.check_empty("syncing")

    def test_sync_then_healthy_hand(self):
        self.status["round_sync_pending"] = True
        self.ingest(["3m"]*13)
        self.check_empty("syncing")
        self.status["round_sync_pending"] = False
        hand = ["1m", "2m", "3m", "4m", "5m", "6m", "1s", "2s", "3s", "E"]
        self.ingest(hand, [{"kind": "pon"}])
        s = self.rt.snapshot()
        self.assertEqual(s["hud_link"]["state"], "live")
        self.assertEqual(s["live_table"]["hero_hand"], hand)
        self.assertEqual(s["decision_analysis"]["best_action"], "1m")
        self.assertIsNone(s["observation"])

    def test_local_practice(self):
        self.rt.execution_backend = "simulator"
        s = self.rt.snapshot()
        self.assertEqual(s["telemetry_source"], "local_env")
        self.assertIsNotNone(s["observation"])


if __name__ == "__main__":
    unittest.main()
