"""在运行环境的沙盒里执行：python.exe relay/test/test_relay.py"""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

HOME = tempfile.mkdtemp()
os.environ["RELAY_DATA"] = HOME
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import relay  # noqa: E402

relay.RESOURCE = relay.load_resource()
FLAGS = Path(HOME) / "skin-flags.json"
stamp = [1_000_000_000]


def flags(**on):  # 和桌面程序一样，每次都写全部开关
    base = {k: bool(on.get(k)) for k in relay.skins.LIVE_FLAGS}
    FLAGS.write_text(json.dumps({"base": base}), "utf-8")
    stamp[0] += 10
    os.utime(FLAGS, (stamp[0], stamp[0]))


class Skins(unittest.TestCase):
    def setUp(self):
        self.hook = relay.ConsumerSkins(relay.RESOURCE)
        self.skin = relay.skins.Skin(self.hook.path, None, relay.RESOURCE, member_id=1, account={"title": 0, "nickname": "t", "loading_image": []})
        self.men, self.women = self.hook.by_sex[2], self.hook.by_sex[1]

    def seen(self):
        view = self.hook.charinfo_view(self.skin)
        return {c["charid"] for c in view["characters"]}, set(view["skins"])

    def test_filters(self):
        self.assertTrue(len(self.men) > 30 and len(self.women) > 60)
        flags()
        everyone, wardrobe = self.seen()
        self.assertEqual((len(everyone), len(wardrobe)), (129, 528))
        flags(hide_male=True)
        chars, skins = self.seen()
        self.assertFalse(chars & self.men)
        self.assertTrue(self.women <= chars and len(skins) < 528)
        flags(hide_female=True)
        chars, _ = self.seen()
        self.assertEqual(chars & self.women, {200001})  # 当前使用的角色始终保留
        self.assertTrue(self.men <= chars)
        flags()
        self.assertEqual(len(self.seen()[0]), 129)

    def test_random(self):
        self.skin.characterinfo["character_sort"] = [200011, 200002]
        flags(random_star_char=True)
        self.hook.charinfo_view(self.skin)
        picks = [relay.pick(self.skin, self.hook.male_chars) for _ in range(200)]
        self.assertEqual({c["charid"] for c, _ in picks}, {200011, 200002})
        self.assertGreater(len({s for _, s in picks}), 2)
        flags(random_star_char=True, random_all_char=True, hide_male=True)
        self.hook.charinfo_view(self.skin)
        picks = {relay.pick(self.skin, self.hook.male_chars)[0]["charid"] for _ in range(400)}
        self.assertFalse(picks & self.men)
        self.assertGreater(len(picks), 40)
        self.assertEqual(self.skin.character["skin"], 400101)  # 随机不改存档


class Records(unittest.TestCase):
    """把 MJAI 牌谱倒着写成雀魂的牌谱格式，再转回来，应该一模一样。REPLAY_SAMPLES 指定样本目录。"""

    def back(self, events):
        pb, recs = relay.records.pb, []
        t = lambda p: (str("ESWNPFC".index(p) + 1) + "z") if p in "ESWNPFC" else "0" + p[1] if p.endswith("r") else p
        add = lambda m: recs.append(pb.Wrapper(name=".lq." + type(m).__name__, data=m.SerializeToString()).SerializeToString())
        doras, i = [], 0
        while i < len(events):
            e = events[i]
            k = e["type"]
            nxt = events[i + 1] if i + 1 < len(events) else {}
            if k == "start_kyoku":
                doras = [t(e["dora_marker"])]
                hands = [[t(x) for x in h] for h in e["tehais"]]
                hands[e["oya"]].append(t(nxt["pai"]))
                add(pb.RecordNewRound(chang="ESWN".index(e["bakaze"]), ju=e["kyoku"] - 1, ben=e["honba"], liqibang=e["kyotaku"], doras=doras,
                                      scores=e["scores"], **{f"tiles{n}": h for n, h in enumerate(hands)}))
                i += 1
            elif k == "dora":
                doras.append(t(e["dora_marker"]))
                last = pb.Wrapper.FromString(recs.pop())
                m = getattr(pb, last.name[4:]).FromString(last.data)
                del m.doras[:]
                m.doras.extend(doras)
                add(m)
            elif k == "tsumo":
                add(pb.RecordDealTile(seat=e["actor"], tile=t(e["pai"])))
            elif k == "reach":
                e = nxt
                add(pb.RecordDiscardTile(seat=e["actor"], tile=t(e["pai"]), moqie=e["tsumogiri"], is_liqi=True))
                i += 1
            elif k == "dahai":
                add(pb.RecordDiscardTile(seat=e["actor"], tile=t(e["pai"]), moqie=e["tsumogiri"]))
            elif k in ("chi", "pon", "daiminkan"):
                add(pb.RecordChiPengGang(seat=e["actor"], type=("chi", "pon", "daiminkan").index(k), tiles=[t(x) for x in e["consumed"]] + [t(e["pai"])],
                                         froms=[e["actor"]] * len(e["consumed"]) + [e["target"]]))
            elif k in ("ankan", "kakan"):
                add(pb.RecordAnGangAddGang(seat=e["actor"], type=2 if k == "kakan" else 3, tiles=t(e.get("pai") or sorted(e["consumed"])[0])))
            elif k == "hora":
                wins = [e]
                while events[i + 1]["type"] == "hora":
                    i += 1
                    wins.append(events[i])
                add(pb.RecordHule(hules=[pb.HuleInfo(seat=w["actor"], zimo=w["actor"] == w["target"], li_doras=[t(x) for x in w.get("ura_markers") or []]) for w in wins],
                                  delta_scores=[sum(w["deltas"][s] for w in wins) for s in range(4)]))
            elif k == "ryukyoku":
                add(pb.RecordNoTile(scores=[pb.NoTileScoreInfo(delta_scores=e.get("deltas") or [0] * 4)]))
            i += 1
        body = pb.GameDetailRecords(records=recs)
        return pb.Wrapper(name=".lq.GameDetailRecords", data=body.SerializeToString()).SerializeToString()

    def test_round_trip(self):
        folder = os.environ.get("REPLAY_SAMPLES")
        if not folder:
            self.skipTest("没有指定样本")
        kinds, files = set(), sorted(Path(folder).glob("*.jsonl"))[:40]
        keep = lambda e: {k: v for k, v in e.items() if not (k == "pai" and e["type"] == "ankan") and k in ("type", "actor", "target", "pai", "bakaze", "kyoku", "honba", "kyotaku", "oya", "scores", "tehais", "dora_marker", "tsumogiri", "deltas")
                          } | ({"consumed": sorted(e["consumed"])} if "consumed" in e else {})
        for f in files:
            events = [json.loads(line) for line in f.read_text("utf-8").splitlines() if line.strip()]
            events = [e for e in events if e["type"] not in ("start_game", "end_game")]
            if any("?" in h for e in events if e["type"] == "start_kyoku" for h in e["tehais"]):
                continue  # 只记了自己手牌的样本，写不成完整牌谱
            got = relay.records.convert(self.back(events))
            start = next((e for e in events if e["type"] == "start_kyoku"), None)
            if start is None or len(start["scores"]) != 4:  # 没打完就断了的，和三人麻将
                self.assertIsNone(got)
                continue
            self.assertEqual((got[0]["type"], got[-1]["type"]), ("start_game", "end_game"))
            events = [{"type": "ryukyoku", "deltas": e.get("deltas") or [0] * 4} if e["type"] == "ryukyoku" else e for e in events]
            self.assertEqual([keep(e) for e in got[1:-1]], [keep(e) for e in events], f.name)
            kinds |= {e["type"] for e in events}
        print(len(files), "份牌谱，", sorted(kinds))


class Boundary(unittest.TestCase):
    def test_skins_only(self):
        names = {m.split(".")[0] for m in sys.modules} | set(sys.modules)
        for bad in ("exec_bridge", "mortal_integration", "mhm.hook.telemetry", "mhm.majsoul2mjai", "mhm.libriichi_helper"):
            self.assertNotIn(bad, names)
            self.assertFalse(list(ROOT.rglob(bad.split(".")[-1] + ".py")))
        self.assertFalse((ROOT / "account").exists() and any((ROOT / "account").iterdir()))


unittest.main(verbosity=1)
