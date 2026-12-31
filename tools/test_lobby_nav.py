"""Offline navigation fixtures. No windows, mouse or network."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "consumer-runtime"))
from backend.lobby_nav import lobby_landmarks, submenu_back


def label(name, u=.19, v=.08):
    return dict(norm=name, u=u, v=v)


def fixture(h, reverse=False, duplicate=False):
    w = round(16*h/9)
    img = np.full((h, w, 3), [18, 53, 97], np.uint8)
    y, x = np.mgrid[:int(.15*h), :int(.16*w)]
    dy = abs(y-.075*h)
    for u in ([.05, .115] if duplicate else [.05]):
        mask = (dy <= .021*h) & (abs(x-u*w-(-1 if reverse else 1)*.72*dy) <= .003*h)
        img[:len(y), :x.shape[1]][mask] = 225
    return img


class Navigation(unittest.TestCase):
    def test_versions(self):
        for rank, mode in [("段位場","友人場"), ("段位戦","友人戦"), ("Ranked Match","Friendly Match")]:
            lines = [label(rank,.48,.26), label(mode,.48,.57)]
            nav = lobby_landmarks(lines)
            self.assertTrue(nav['lobby'])
            self.assertIs(nav['ranked'], lines[0])

    def test_duplicates_and_badges(self):
        self.assertFalse(lobby_landmarks([label("商店",.22,.81)]*3)['lobby'])
        self.assertFalse(lobby_landmarks([label("段位场",.7,.42),label("友人场·四人东")])['lobby'])
        self.assertIsNone(submenu_back(fixture(720), [label("友人场·四人东")], "友人场"))

    def test_no_click_without_control(self):
        self.assertIsNone(submenu_back(None, [label("shop")]))
        self.assertIsNone(submenu_back(fixture(720), []))
        self.assertIsNone(submenu_back(fixture(720,reverse=True), [label("商店")]))
        self.assertIsNone(submenu_back(fixture(720,duplicate=True), [label("设置")]))

    def test_arrow(self):
        for h in (540, 720, 768, 1080, 1440, 2160):
            back = submenu_back(fixture(h), [label("设置")])
            self.assertIsNotNone(back, h)
            self.assertAlmostEqual(back["u"], .054, delta=.003)
            self.assertAlmostEqual(back["v"], .075, delta=.003)

    def test_ocr(self):
        back = submenu_back(None, [label("settings"),label("← Back",.06)])
        self.assertEqual(back["u"], .06)
        self.assertIsNone(submenu_back(None, [label("settings"),label("← Back",.64)]))


if __name__ == "__main__":
    unittest.main()
