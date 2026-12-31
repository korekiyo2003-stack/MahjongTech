"""Offline target validation, with normalized viewport coordinates."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "consumer-runtime"))
from backend import continuation as c


class Navigation(unittest.TestCase):
    def analysis(self, screen, key, x, y, text=""):
        target = Obj(x_1280=x, y_720=y, name=key, score=.95, grounded=True, locked=False)
        return Obj(screen=screen, confidence=.94, targets={key:target}, details={"dialog_text":text})

    def test_bounds_and_page(self):
        for key, (screen, (l,t,r,b)) in c._CONTROLS.items():
            with self.subTest(key=key):
                a = self.analysis(screen,key,(l+r)/2,(t+b)/2)
                self.assertTrue(c.usable(a,key))
                a.screen = "in_game"
                self.assertFalse(c.usable(a,key))
                for x,y in ((l-1,t),(l,t-1),(r+1,b),(r,b+1),(float("nan"), t),("3",t)):
                    self.assertFalse(c.usable(self.analysis(screen,key,x,y),key))

    def test_evidence(self):
        key = "ranked_entry"
        a = self.analysis("lobby",key,900,216)
        a.confidence = .12
        self.assertFalse(c.usable(a,key))
        for name,value in (("score",.1),("score",float("inf")),("name","confirm"),
                           ("locked",True),("grounded",False)):
            a = self.analysis("lobby",key,900,216)
            setattr(a.targets[key],name,value)
            self.assertFalse(c.usable(a,key))

    def test_reward_and_rematch(self):
        key = "dialog_confirm"
        a = self.analysis("dialog",key,640,562,"获得奖励")
        a.targets[key].cv_method = "reward_overlay"
        self.assertTrue(c.dialog_ready(a))
        a.details["dialog_text"] = "重新连接"
        self.assertFalse(c.dialog_ready(a))
        self.assertTrue(c.dialog_ready(self.analysis("dialog",key,527,528,"再来一局")))
        self.assertFalse(c.dialog_ready(self.analysis("dialog",key,527,528,"确认退出匹配对局")))

    def test_scroll_anchor(self):
        a = self.analysis("tier_list","tier_gold",880,380)
        a.locked_tiers = ["gold"]
        self.assertFalse(c.usable(a,"tier_gold"))
        self.assertEqual(c.scroll_plan(a,"silver")[0],1)
        a.targets["tier_gold"].x_1280 = 10
        self.assertIsNone(c.scroll_plan(a,"silver"))


if __name__ == "__main__":
    unittest.main()
