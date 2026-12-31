"""Offline regression for animated table backgrounds and missing controls."""
import sys
import unittest
from pathlib import Path
import numpy as np

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / p) for p in ("consumer-runtime", "consumer-runtime/vendor", "relay")]
from backend import screen_vision as screen, vision_cv as cv


class DynamicTable(unittest.TestCase):
    def board(self):
        frame = np.full((720, 1280, 3), 35, dtype=np.uint8)
        frame[275:289, 612:660] = [35, 165, 179]
        frame[640:710, 200:910] = 231
        frame[670:690, 210:900:3] = 12
        return frame

    def test_no_navigation_on_table(self):
        rec = screen.WindowVisionRecognizer(use_ocr=False)
        for shift in (0, 70, 140):
            f = self.board()
            f[300:550, shift:shift+300] = [223, 100, 42]
            view = rec.analyze_screen_state(f, expected_phase="settling")
            self.assertEqual(view.screen, "in_game")
            self.assertFalse(view.targets)

    def test_requires_both_regions(self):
        for region in (slice(250,310), slice(630,None)):
            f = self.board()
            f[region] = 0
            self.assertFalse(screen.active_table(f))
        self.assertFalse(screen.active_table(self.board() // 2))

    def test_colored_scenery_without_text(self):
        f = self.board()
        f[500:595, 580:750] = [205, 93, 27]
        f[510:570:4, 600:730] = 245
        f[511:571:4, 600:730] = 20
        f[500:595, 780:940] = 88
        for intent in ("reach", "pass", "pon", "chi", "kan", "hora"):
            with self.subTest(intent=intent):
                hit = cv.verify_action_roi(f, intent, .85, "auto")
                self.assertFalse(hit.get("client_xy"))
                self.assertNotEqual(hit.get("verification_status"), "verified")

    def test_hand_alignment_low_contrast_and_glare_safety(self):
        hit = dict(tile="S", client_xy=(250, 660), target_bbox=(220, 610, 280, 710))
        # Dark flat background must still be rejected as 'reference has no glyph'.
        dark = np.full((720, 1280, 3), 42, dtype=np.uint8)
        ok, reason = cv.hand_alignment(dark, dark.copy(), hit)
        self.assertFalse(ok)
        self.assertEqual(reason, "reference has no glyph")

        # Pale skin where grayscale mean is nearly uniform (std < 9) but red/blue channels carry clear stroke contrast.
        before = np.full((720, 1280, 3), [210, 210, 210], dtype=np.uint8)
        before[642:678, 244:256] = [245, 200, 185]  # mean=(210) identical to background, R-channel std > 9!
        after = np.full((720, 1280, 3), [210, 210, 210], dtype=np.uint8)
        after[632:668, 244:256] = [245, 200, 185]  # hovered up by 10 px
        offset = []
        ok, detail = cv.hand_alignment(before, after, hit, offset)
        self.assertTrue(ok, detail)
        self.assertEqual(len(offset), 1)
        self.assertLessEqual(abs(offset[0] + 10), 2)

        # Glare-washed bright ivory tile with real vertical tile seams tracks vertical shift safely.
        glare_before = np.full((720, 1280, 3), 50, dtype=np.uint8)
        glare_before[612:708, 224:276] = 225
        glare_after = np.full((720, 1280, 3), 50, dtype=np.uint8)
        glare_after[602:698, 224:276] = 225
        offset = []
        ok, detail = cv.hand_alignment(glare_before, glare_after, hit, offset)
        self.assertTrue(ok, detail)
        self.assertIn("bright face", detail)
        self.assertEqual(offset, [-10])

        # Bright flat region without vertical tile seams must still be rejected.
        flat_bright = np.full((720, 1280, 3), 225, dtype=np.uint8)
        ok, reason = cv.hand_alignment(flat_bright, flat_bright.copy(), hit)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
