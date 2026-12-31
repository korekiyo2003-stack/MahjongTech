"""The monitor can expose visual context without disclosing OCR data or reusing an old frame."""
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / x) for x in ("consumer-runtime", "consumer-runtime/vendor", "relay", "tools")]
from backend.monitor import MonitorController
from continuation_replay import summarize


class ThemeStatus(unittest.TestCase):
    def test_diagnostics_are_current_and_whitelisted(self):
        ctrl = MagicMock()
        ctrl._lock = Lock()
        ctrl._auto_next_state = {}
        ctrl._invalidate_navigation_frame.side_effect = lambda: MonitorController._invalidate_navigation_frame(ctrl)
        win = dict(pid=22, hwnd=5, detected=True, client_rect=(20, 30, 1280, 720))
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        theme = dict(color="blue", brightness=63, confidence=.75, samples=12, adapted=True)
        ctrl.vision_recognizer.analyze_screen_state.return_value = SimpleNamespace(
            screen="settlement", confidence=.8, details={"table_theme": dict(theme, ocr="private")})
        pair = (frame, frame, {"client_size": (1280, 720)})
        with patch("backend.monitor.detect_game_window", return_value=win), \
                patch("backend.monitor.enrich_window_info", side_effect=lambda info: info), \
                patch("backend.monitor.capture_window_client_rgb_detail", return_value=pair):
            MonitorController._capture_navigation_frame(ctrl, expected_phase="settling")
        self.assertEqual(ctrl._auto_next_state["table_theme"], theme)
        ctrl.config = SimpleNamespace(auto_next_tier="test", auto_next_players="4p", auto_next_round_mode="south")
        ctrl._stats = {"auto_next_errors": 0}
        with TemporaryDirectory() as d:
            log = ctrl._auto_next_error_log_path = Path(d)/"events.log"
            MonitorController._log_auto_next_error(ctrl, "test", "test", severity="warning")
            event = json.loads(log.read_text("utf8"))
            self.assertEqual(event["details"]["table_theme"], theme)
            self.assertNotIn("private", log.read_text("utf8"))
            self.assertEqual(summarize(log)["table_colors"], {"blue": 1})
        ctrl._invalidate_navigation_frame()
        self.assertIsNone(ctrl._auto_next_state.get("table_theme"))


if __name__ == "__main__":
    unittest.main()
