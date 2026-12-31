"""Fixture-only offline replay tests. No model, game, account or network required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


def setUpModule():
    global study, rr
    root = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(root.cleanup)
    base = Path(root.name)
    env = patch.dict(os.environ, MAHJONGTECH_HOME=root.name, REPLAYS_DIR=str(base / "replays"),
                     STUDY_DATA=str(base / "study"), MODELS_DIR=str(base / "models"))
    env.start()
    unittest.addModuleCleanup(env.stop)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "study"))
    import study
    rr = study.rr


class StudyIntegrity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.imports = self.root / "imported"
        self.imports.mkdir()
        locations = patch.multiple(rr, REPLAYS_DIR=self.root, IMPORT_DIR=self.imports)
        locations.start()
        self.addCleanup(locations.stop)

    def write_replay(self, path, events):
        path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8-sig")

    def test_bad_headers_remain_listed_without_unsafe_metadata(self):
        valid = dict(type="start_game", names=["A", "B", "C", "D"], seat=2, room="east")
        self.write_replay(self.imports / "good.jsonl", [valid])
        for i, bad in enumerate((None, 1, "seat", ["room"], {"names": ["x"]},
                                 dict(type="start_game", seat=True, names=[{}, 2, 1, 3], room=["bad"]))):
            self.write_replay(self.root / f"bad-{i}.jsonl", [bad])
        (self.root / "broken.json").write_text("{")
        (self.root / "unreadable.jsonl").write_bytes(b"\xff")
        items = study.list_replays()["items"]
        self.assertEqual(len(items), 9)
        for item in items:
            self.assertTrue(Path(item["path"]).is_file())
            if item["name"] == "good.jsonl":
                self.assertEqual((item["seat"], item["names"], item["room"]), (2, valid["names"], "east"))
            else:
                self.assertFalse({"seat", "room", "names"} & item.keys())

    def test_bad_records_and_live_feeds_do_not_pollute_stats(self):
        start = dict(type="start_kyoku", scores=[25000] * 4, oya=0)
        end = dict(type="end_game")
        game = [dict(type="start_game", seat=2), start,
                dict(type="hora", actor=2, target=1, deltas=[0, -2000, 2000, 0]),
                dict(type="end_kyoku"), end]
        self.write_replay(self.imports / "good.jsonl", game)
        self.write_replay(self.root / "LIVE_match_old.jsonl", game)
        (self.root / "partial.jsonl").write_text('{"type":"start_kyoku"}\n{')
        for i, bad in enumerate((None, [], 0, "end_kyoku", dict(type="hora", deltas=[0]),
                                 dict(type="hora", deltas=[0, "oops", 0, 0]),
                                 dict(type="reach_accepted", actor=-1))):
            self.write_replay(self.root / f"bad-{i}.jsonl", [start, bad, end])
        self.write_replay(self.root / "stats-error.jsonl", [dict(type="start_game", seat=3),
                          dict(type="start_kyoku", scores=[25000] * 3), end])
        result = rr.tactical_stats(0, None)
        self.assertEqual([g["name"] for g in result["games"]], ["good.jsonl"])
        self.assertEqual(result["total"]["games"], 1)
        self.assertEqual(result["total"]["win_points"], 2000)
        self.assertEqual(result["games"][0]["final_score"], 27000)
        self.assertEqual(rr.tactical_stats(0, "")["games"], [])
        self.assertEqual(len(study.list_replays()["items"]), 11)

    def test_multiple_ron_counts_one_deal_in_per_round_but_all_points(self):
        events = [
            dict(type="start_kyoku", scores=[25000] * 4),
            dict(type="hora", actor=1, target=0, deltas=[-1000, 1000, 0, 0]),
            dict(type="hora", actor=2, target=0, deltas=[-2000, 0, 2000, 0]),
            dict(type="end_kyoku"),
            dict(type="start_kyoku", scores=[22000, 26000, 27000, 25000]),
            dict(type="hora", actor=3, target=0, deltas=[-4000, 0, 0, 4000]),
        ]
        result = rr.game_stats(events, 0)
        self.assertEqual((result["dealin"], result["dealin_points"], result["final_score"]), (2, 7000, 18000))
        self.assertEqual([r["delta"] for r in rr.kyoku_results(events, 0)], [-3000, -4000])

    def test_only_accepted_riichi_deposits_reduce_round_delta(self):
        events = [
            dict(type="start_kyoku", scores=[25000] * 4),
            dict(type="reach", actor=0),
            dict(type="reach_accepted", actor=0),
            dict(type="reach_accepted", actor=1),
            dict(type="hora", actor=0, target=2, deltas=[5000, 0, -3000, 0]),
            dict(type="end_kyoku"),
            dict(type="start_kyoku", scores=[29000, 24000, 22000, 25000]),
            dict(type="reach", actor=0),
            dict(type="hora", actor=2, target=0, deltas=[-3000, 0, 3000, 0]),
        ]
        self.assertEqual([r["delta"] for r in rr.kyoku_results(events, 0)], [4000, -3000])
        self.assertEqual(rr.game_stats(events, 0)["final_score"], 26000)
        self.assertGreater(rr.REVIEW_VERSION, 1)


if __name__ == "__main__":
    unittest.main()
