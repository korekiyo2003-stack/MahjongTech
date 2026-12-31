"""No window, input, game connection or OCR process is required."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from threading import Event, Lock
from tempfile import TemporaryDirectory

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / x) for x in ("consumer-runtime", "consumer-runtime/vendor", "relay", "tools")]
from backend import continuation, screen_vision as vision


def line(text, x, y):
    return dict(text=text, cx=x, cy=y)


CARDS = [line("四 人 争", 905, 380), line("在线：339", 910, 321),
         line("在线：2858", 912, 432), line("段 位 不 符", 908, 501)]
REJECTION = [line("嗨呀，您当前的段位无法进入这个房间", 640, 290),
             line("去合适的场次", 640, 337), line("确认", 640, 469)]


class Navigation(unittest.TestCase):
    def setUp(self):
        self.rec = vision.WindowVisionRecognizer()
        self.rec._templates.clear()
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.frame[345:414, 765:1065] = [18, 93, 183]

    def analyze(self, lines, phase=None):
        return self.rec.analyze_screen_state(self.frame, expected_phase=phase, ocr_lines=lines)

    def test_dialog_text_and_button_are_distinct(self):
        for msg, expected in (("服务器连接超时", "disconnect"), ("错误码 103", "maintenance"),
                              ("段位晋升", "promotion"), ("要再进行匹配对局吗", "rematch"),
                              ("确认退出匹配对局", "unknown"), ("错误码 1038", "unknown")):
            with self.subTest(msg=msg):
                a = self.analyze([line(msg, 625, 320), line("确认", 643, 476)])
                self.assertEqual(a.screen, "dialog")
                self.assertEqual(continuation.dialog_kind(a.details), expected)
                self.assertEqual(continuation.dialog_ready(a), expected != "unknown")
        a = self.analyze([line("是否确认重新连接", 640, 424)])
        self.assertFalse(continuation.dialog_ready(a))

    def test_jp_loading_and_exit_prompt_dialogs(self):
        # Loading screen must classify as 'loading' with no clickable targets.
        loading = self.analyze([line("ロビーにアクセス中...", 640, 628), line("100%", 640, 682)], "confirming_queue")
        self.assertEqual(loading.screen, "loading")
        self.assertFalse(loading.targets)

        # Exit-game confirmation modal must NEVER expose dialog_confirm ('はい'), only dialog_dismiss ('いいえ').
        ex = self.analyze([
            line("ゲームを終了しますか？", 640, 336),
            line("はい", 522, 466),
            line("いいえ", 756, 466),
            line("確認", 1165, 668),
        ], "settling")
        self.assertEqual(ex.screen, "dialog")
        self.assertEqual(continuation.dialog_kind(ex.details), "exit_prompt")
        self.assertNotIn("dialog_confirm", ex.targets)
        self.assertIn("dialog_dismiss", ex.targets)
        self.assertTrue(continuation.dialog_ready(ex))

        # Without the right-side dismiss button, exit_prompt must NOT be clickable.
        ex_only_yes = self.analyze([line("ゲームを終了しますか？", 640, 336), line("はい", 522, 466)], "settling")
        self.assertEqual(ex_only_yes.screen, "dialog")
        self.assertFalse(continuation.dialog_ready(ex_only_yes))

    def test_background_notice_does_not_cover_queue(self):
        a = self.analyze([line("服务器维护", 90, 50), line("队列中", 114, 658)], "matching")
        self.assertEqual(a.screen, "matching")
        self.assertTrue(a.details["queue_label_visible"])

    def test_dark_table_alone_is_not_result(self):
        self.assertIsNone(vision._score_animation(self.frame))
        self.frame[30:90, 540:760] = 255
        self.assertIsNone(vision._score_animation(self.frame))

    def test_sloped_result_is_passive_across_cloths_and_resolutions(self):
        for w, h, bg in ((640, 360, (28, 70, 105)), (1280, 720, (71, 38, 87)),
                         (1920, 1080, (180, 190, 170))):
            with self.subTest(size=(w, h)):
                image = np.full((h, w, 3), bg, dtype=np.uint8)
                y, x = np.ogrid[:h, :w]
                x, y = x/w, y/h
                image[(x > .50) & (y > .21) & (y < .90-.22*x)] = [54, 82, 134]
                image[(x > .53) & (abs(y-.90+.22*x) < .009)] = [190, 97, 63]
                self.assertIsNone(vision._score_animation(image))
                row = (x > .38) & (x < .90) & (abs(y-.264+.20*x) < .04)
                image[row & (x % .04 < .035)] = [210, 210, 204]
                self.assertEqual(vision._score_animation(image), "hand_breakdown")
                result = self.rec.analyze_screen_state(image, expected_phase="settling", ocr_lines=[])
                self.assertEqual(result.screen, "settlement")
                self.assertFalse(result.targets)
                self.assertNotEqual(self.rec.analyze_screen_state(
                    image, expected_phase="selecting_mode", ocr_lines=[]).screen, "settlement")

    def test_rank_title_and_bars_on_bright_skin(self):
        self.frame[:] = [119, 117, 150]
        self.frame[45:72, 602:627] = self.frame[45:72, 634:664] = 245
        self.frame[143:215, 570:933] = [188, 44, 53]
        self.frame[165:190, 696:798] = 235
        self.assertIsNone(vision._score_animation(self.frame))
        self.frame[270:337, 648:953] = [47, 68, 106]
        self.frame[288:318, 729:819] = 245
        self.assertEqual(vision._score_animation(self.frame), "rank_bars")
        self.assertFalse(self.analyze([], "settling").targets)

    def test_player_title_is_not_a_result(self):
        for text in ("连胜之道", "3连胜之道", "连胜"):
            a = self.analyze([line(text, 893, 503)], "settling")
            self.assertNotEqual(a.screen, "settlement")
            self.assertFalse(a.targets)
        self.assertEqual(self.analyze([line("连胜 3", 900, 360)], "settling").screen, "settlement")

    def test_theme_hue_consensus_and_low_confidence(self):
        import json
        swatches = {
            "red": (158, 42, 47), "orange": (191, 104, 40), "yellow": (190, 177, 35),
            "green": (55, 156, 70), "cyan": (29, 133, 131), "blue": (29, 86, 158),
            "purple": (101, 50, 160), "pink": (148, 51, 128), "neutral": (105, 98, 105),
        }
        for name, rgb in swatches.items():
            for factor in (.55, 1, 1.2):
                with self.subTest(name=name, factor=factor):
                    self.frame[:] = np.array(rgb) * factor
                    # Portrait and tile river must not drive the table vote.
                    self.frame[130:570, 455:825] = [238, 161, 56]
                    theme = vision._table_theme(self.frame)
                    self.assertEqual(theme["color"], name)
                    self.assertGreater(theme["confidence"], .75)
                    self.assertEqual(json.loads(json.dumps(theme)), theme)
                    self.assertIsNone(vision._score_animation(self.frame))
        # Overexposed red channel must not erase a clearly colored surface.
        self.frame[:] = [252, 112, 211]
        self.assertEqual(vision._table_theme(self.frame)["color"], "pink")
        self.frame[:, :640] = [165, 33, 29]
        self.frame[:, 640:] = [165, 29, 33]
        self.assertEqual(vision._table_theme(self.frame)["color"], "red")
        self.frame[:, :640] = [20, 115, 88]
        self.assertEqual(vision._table_theme(self.frame)["color"], "unknown")
        for value in (0, 9, 252):
            self.frame[:] = value
            self.assertEqual(vision._table_theme(self.frame)["color"], "unknown")
        self.assertEqual(vision._table_theme(self.frame[:90])["color"], "unknown")

    def test_blue_cloth_and_white_tiles_need_panel_boundaries(self):
        self.frame[:] = [35, 78, 163]
        for x, y in ((540, 193), (540, 550), (250, 360), (820, 360)):
            self.frame[y+20:y+42, x+65:x+170] = 245
        for factor in (.62, 1):
            image = (self.frame * factor).astype(np.uint8)
            result = self.rec.analyze_screen_state(image, expected_phase="settling", ocr_lines=[])
            self.assertEqual(result.screen, "unknown")
            self.assertFalse(result.targets)
            self.assertEqual(result.details["table_theme"]["color"], "blue")
            self.assertFalse(result.details["table_theme"]["adapted"])

    def test_transition_and_dim_panel_recovery_produce_no_button(self):
        for bg, color in (((32, 63, 182), "blue"), ((46, 98, 54), "green"),
                          ((123, 57, 122), "pink"), ((94, 38, 128), "purple")):
            self.frame[:] = bg
            for x, y in ((540, 193), (540, 550), (250, 360), (820, 360)):
                self.frame[y:y+66, x:x+247] = [66, 83, 127]
                self.frame[y+20:y+43, x+65:x+170] = 245
            for factor in (.1, .65, 1):
                with self.subTest(color=color, factor=factor):
                    image = (self.frame * factor).astype(np.uint8)
                    result = self.rec.analyze_screen_state(image, expected_phase="settling", ocr_lines=[])
                    profile = result.details["table_theme"]
                    self.assertEqual(profile["adapted"], factor == .65)
                    if factor > .1:
                        self.assertEqual(profile["color"], color)
                        self.assertEqual(result.screen, "settlement")
                        self.assertEqual(result.details["score_animation"], "score_panels")
                    else:
                        self.assertIsNone(result.details["score_animation"])
                    self.assertFalse(result.targets)
            # A subsequent unrelated dialog must not inherit the previous theme.
            result = self.analyze(REJECTION, "settling")
            self.assertEqual(result.screen, "dialog")
            self.assertEqual(result.details["table_theme"]["color"], "unknown")

    def test_result_compensation_does_not_normalize_controls(self):
        self.frame[:] = [44, 91, 132]
        self.frame[45:72, 602:627] = self.frame[45:72, 634:664] = 150
        self.frame[143:215, 570:933] = [121, 35, 31]
        self.frame[165:190, 696:798] = 153
        self.frame[270:337, 648:953] = [30, 44, 70]
        self.frame[288:318, 729:819] = 153
        original = self.frame.copy()
        result = self.analyze([], "settling")
        self.assertEqual(result.details["score_animation"], "rank_bars")
        self.assertTrue(result.details["table_theme"]["adapted"])
        self.assertFalse(result.targets)
        self.assertIsNone(self.analyze([], "selecting_mode").details["score_animation"])
        np.testing.assert_array_equal(self.frame, original)

    def test_viewport_conversion(self):
        for w, h, crop in [(1024, 768, (0, 96, 1024, 576)), (2560, 1080, (320, 0, 1920, 1080)),
                           (1920, 1080, (0, 0, 1920, 1080)), (1280, 800, (0, 40, 1280, 720))]:
            with self.subTest(size=(w, h)):
                targets = {"ocr": vision.VisionTarget("confirm", 960, 360, .93),
                           "cv": vision.VisionTarget("dialog_confirm", 640, 540, .96, raw_x=480, raw_y=405)}
                vision._map_client_targets(targets, dict(client_size=(w, h), crop_rect=crop), 960, 540)
                self.assertEqual(targets["ocr"].raw_x, crop[0] + .75 * crop[2])
                self.assertEqual(targets["ocr"].raw_y, h / 2)
                self.assertEqual(targets["cv"].raw_x, w / 2)
                self.assertEqual(targets["cv"].raw_y, crop[1] + .75 * crop[3])

    def test_invalid_crop_disables_targets(self):
        for crop in [(-1, 0, 960, 540), (1, 0, 960, 540), (0, 0, 0, 0), (0, 0), (0, 0, float("nan"), 1)]:
            out = self.rec.analyze_screen_state(self.frame, ocr_lines=CARDS,
                viewport_transform={"client_size": (960, 540), "crop_rect": crop})
            self.assertFalse(out.targets)

    def test_shifted_tiers_and_lock(self):
        result = self.analyze([line("返回 段位场", 900, 172), line("金之间", 835, 316),
                               line("玉之间", 841, 439), line("段位不符", 855, 451)])
        self.assertEqual(result.screen, "tier_list")
        self.assertTrue(continuation.usable(result, "tier_gold"))
        self.assertAlmostEqual(result.targets["tier_jade"].y_720, 439)
        self.assertFalse(continuation.usable(result, "tier_jade"))
        self.assertNotIn("tier_king", result.targets)

    def test_results_without_control(self):
        for lines in ([line("终局", 630, 66)], [line("+31.1+142", 940, 197), line("+4.8+60", 950, 322)]):
            result = self.analyze(lines, "settling")
            self.assertEqual(result.screen, "settlement")
            self.assertNotIn("confirm", result.targets)

    def test_return_requires_control(self):
        lines = [line("商店", 214, 54)]
        self.assertFalse(continuation.usable(self.analyze(lines), "back_btn"))
        seen = self.analyze(lines + [line("返回", 98, 52)])
        self.assertEqual(seen.screen, "wrong_submenu")
        self.assertEqual(seen.targets["back_btn"].x_1280, 98)

    def test_result_confirm_follows_label(self):
        result = self.analyze([line("终局", 630, 66), line("确认", 1024, 609)], "settling")
        self.assertEqual(result.screen, "settlement")
        self.assertTrue(continuation.usable(result, "confirm"))
        self.assertAlmostEqual(result.targets["confirm"].raw_y, 609)

    def test_room_badge_is_not_a_submenu(self):
        for badge in ("友人场·四人人", "友人场·三人南", "比赛场·四人东"):
            a = self.analyze([line(badge, 155, 36)], "settling")
            self.assertEqual(a.screen, "unknown")
            self.assertNotIn("back_btn", a.targets)
        self.assertEqual(self.analyze([line("友人场", 155, 36)]).screen, "wrong_submenu")

    def test_missing_header(self):
        for phase in (None, "selecting_tier", "selecting_mode"):
            with self.subTest(phase=phase):
                result = self.analyze(CARDS, phase)
                self.assertEqual(result.screen, "mode_select")
                self.assertIsNone(result.details["dialog_text"])
                self.assertIn("round_south_4p", result.targets)

    def test_shifted_scaled_drawer(self):
        for scale in (.75, 1, 1.5):
            for dx, dy in ((-80, 18), (62, -22)):
                frame = np.zeros((round(720*scale), round(1280*scale), 3), dtype=np.uint8)
                frame[round((345+dy)*scale):round((414+dy)*scale),
                      round((765+dx)*scale):round((1065+dx)*scale)] = [18, 93, 183]
                lines = [line(ln["text"], ln["cx"]+dx, ln["cy"]+dy) for ln in CARDS]
                out = self.rec.analyze_screen_state(frame, ocr_lines=lines,
                        viewport_transform={"crop_rect": (42, 25, 1920, 1080)})
                target = out.targets["round_south_4p"]
                self.assertEqual(target.cv_method, "mode_card_edges")
                self.assertAlmostEqual(target.x_1280, 915+dx, delta=2)
                self.assertAlmostEqual(target.y_720, 380+dy, delta=4)
                self.assertAlmostEqual(target.raw_x, 42+1.5*(915+dx), delta=3)
                self.assertAlmostEqual(target.raw_y, 25+1.5*(380+dy), delta=6)
                self.assertNotIn("round_east_4p", out.targets)

    def test_lock_beats_recognizable_title(self):
        result = self.analyze(CARDS + [line("四人南", 910, 381), line("段位不符", 912, 386)])
        self.assertTrue(result.targets["round_south_4p"].locked)

    def test_adjacent_card_does_not_extend_red_mask(self):
        self.frame[416:418, 765:1065] = [18, 93, 183]
        self.frame[414:416, 858:970] = [220, 20, 18]
        self.frame[409:414, 765:1065] = 0
        result = self.analyze(CARDS)
        self.assertTrue(continuation.usable(result, "round_south_4p"))
        self.assertAlmostEqual(result.targets["round_south_4p"].y_720, 377, delta=1)

    def test_drawer_fallback_requires_visible_card(self):
        rows = [dict(norm=text, u=.47, v=y/720) for text, y in (
            ("四人尔", 261), ("在:346", 313), ("四人争", 375), ("在饩:28", 425))]
        with patch.object(vision, "_get_shared_ocr_worker") as worker:
            worker.return_value.recognize.return_value = rows
            found = vision._drawer_rows(self.frame, self.frame)
            self.assertIn("round_south_4p", vision._mode_cards(self.frame, found))
            self.frame.fill(0)
            self.assertEqual(vision._drawer_rows(self.frame, self.frame), [])

    def test_no_card_or_red_overlay(self):
        self.frame[365:390, 880:956] = [225, 80, 43]
        self.assertNotIn("round_south_4p", self.analyze(CARDS).targets)
        self.frame.fill(0)
        self.assertNotIn("round_south_4p", self.analyze(CARDS, "selecting_mode").targets)

    def test_mixed_or_cropped_pair(self):
        for second in ("三人粼", "模糊"):
            lines = [line("四人争", 910, 270), line(second, 910, 380)] + CARDS[1:3]
            self.frame[360:380, 888:925] = [190, 200, 210]
            result = self.analyze(lines)
            self.assertNotIn("round_south_4p", result.targets)
            self.assertNotIn("round_east_3p", result.targets)

    def test_three_player_pair(self):
        lines = [line("三人粼", 900, 275), line("三人争", 900, 380)] + CARDS[1:3]
        result = self.analyze(lines)
        self.assertIn("round_south_3p", result.targets)
        self.assertNotIn("round_south_4p", result.targets)

    def test_foreground_rejection(self):
        result = self.analyze(CARDS + REJECTION)
        self.assertEqual(result.screen, "dialog")
        self.assertTrue(continuation.dialog_ready(result))
        self.assertTrue(continuation.rejection_message(result.details["dialog_text"]))
        self.assertNotIn("段 位 不 符", result.details["dialog_text"])

    def test_unlocated_confirmation(self):
        result = self.analyze(REJECTION[:1])
        self.assertEqual(result.screen, "dialog")
        self.assertFalse(continuation.dialog_ready(result))

    def test_estimate_is_not_button(self):
        point = vision.VisionTarget("dialog_confirm", 640, 470, .8, grounded=False)
        self.assertFalse(continuation.dialog_ready(SimpleNamespace(targets={"dialog_confirm": point})))

    def test_server_error(self):
        result = self.analyze(CARDS + [line("服务器维护中", 630, 305), REJECTION[-1]])
        self.assertEqual(result.screen, "dialog")
        self.assertFalse(continuation.rejection_message(result.details["dialog_text"]))

    def test_tier_page(self):
        result = self.analyze([line("返回 段位场", 910, 172), line("金之间", 912, 277),
                               line("玉之间", 910, 381)] + CARDS[1:])
        self.assertEqual(result.screen, "tier_list")

    def test_duplicate_count(self):
        result = self.analyze([CARDS[0], CARDS[2], CARDS[2]])
        self.assertFalse(result.details["mode_card_layout"])

    def test_native_fallback(self):
        with patch.object(vision, "_get_shared_ocr_worker") as get_worker:
            worker = get_worker.return_value
            for first in ([], [line("0", 670, 390)]):
                worker.reset_mock()
                worker.recognize.side_effect = [self.rec._run_ocr(self.frame, first),
                                                self.rec._run_ocr(self.frame, CARDS)]
                result = self.rec.analyze_screen_state(self.frame, ocr_rgb=self.frame.view())
                self.assertEqual(result.screen, "mode_select")
                self.assertEqual(worker.recognize.call_count, 2)
                self.assertTrue(worker.recognize.call_args.kwargs["native"])

    def test_replay_no_worker(self):
        with patch.object(vision, "_get_shared_ocr_worker") as get_worker:
            self.analyze([])
            get_worker.assert_not_called()


class Diagnostics(unittest.TestCase):
    def test_counts_only_adjacent_step_retries(self):
        from continuation_replay import summarize
        with TemporaryDirectory() as directory:
            path = Path(directory) / "errors.log"
            timeout = '{"code":"auto_next_max_steps_exceeded"}'
            retry = '{"code":"auto_next_infinite_retry","details":{"outcome":"max_steps"}}'
            path.write_text("\n".join([timeout, retry, timeout, "{", retry]), encoding="utf-8-sig")
            report = summarize(path)
            self.assertEqual(report["events"], 4)
            self.assertEqual(report["malformed"], 1)
            self.assertEqual(report["adjacent_step_retries"], 1)


class Recovery(unittest.TestCase):
    def setUp(self):
        from backend.monitor import MonitorController
        from threading import RLock
        self.cls = MonitorController
        self.ctrl = ctrl = MagicMock()
        ctrl._lock = RLock()
        ctrl._resync_lock = Lock()
        ctrl._watcher_stop = Event()
        ctrl._managed_pid = None
        ctrl._relay_seen = 1
        ctrl._relay_next = ctrl._resync_due = 0.
        ctrl._relay_retries = ctrl._resync_attempts = 0
        ctrl._relay_lost = ctrl._force_resync_requested = ctrl._game_closed = False
        ctrl._active_anomalies = {}
        ctrl._anomaly_history = []
        ctrl._auto_next_state = dict(active=True, games_started=0, phase="matching")
        ctrl._auto_next_match_started = False
        ctrl._match_start_seen = False
        ctrl._match_queue_confirmed = ctrl._match_queue_protocol_confirmed = False
        ctrl._stats = dict(auto_next_matches_started=0, majsoul_messages=0)
        ctrl._match_req_seq = 0
        ctrl._action_epoch = 9
        ctrl.state_engine.game_started = ctrl.state_engine.kyoku_active = True
        ctrl.runtime.real_executor._last_client_frame = None
        ctrl.runtime.majsoul_bridge.feed_events.return_value = []
        ctrl._normalize_msg_type = MonitorController._normalize_msg_type
        for method in ("_mark_relay_ready", "_confirm_match_queue", "_record_anomaly",
                       "_resolve_navigation_errors", "_clear_anomaly"):
            getattr(ctrl, method).side_effect = getattr(MonitorController, method).__get__(ctrl)

    def test_disconnect_recovery(self):
        c = self.ctrl
        with patch("backend.monitor.time.monotonic", return_value=11) as clock:
            self.cls._check_transport(c)
            self.cls._check_transport(c)
            self.assertEqual(c._action_epoch, 10)
            c.runtime.connect_majsoul.assert_called_once()
            self.assertEqual(c._relay_phase, "reconnecting")
            self.assertIn("transport_interrupted", c._active_anomalies)
            self.cls.process_majsoul_message(c, dict(method="test.notice"))
            self.assertTrue(c._relay_lost)
            self.assertFalse(self.cls._heartbeat(c, False)["need_resync"])
            self.assertEqual(c._relay_phase, "syncing")
            self.assertTrue(self.cls._heartbeat(c, True)["need_resync"])
            self.assertFalse(self.cls._heartbeat(c, True)["need_resync"])
            clock.return_value = 14
            self.assertTrue(self.cls._heartbeat(c, True)["need_resync"])
            c._restore_round.return_value = dict(ok=True, kyoku_active=True)
            self.cls.resync_majsoul_messages(c, [dict(method="test.round")], state_only=True)
            self.assertFalse(c._relay_lost)
            self.assertEqual(c._relay_phase, "online")
            self.assertEqual(c._resync_attempts, 0)
            self.assertNotIn("transport_interrupted", c._active_anomalies)
            self.assertEqual(len(c._anomaly_history), 1)

    def test_recovery_rate_and_explicit_refresh(self):
        c = self.ctrl
        c._relay_lost = True
        with patch("backend.monitor.time.monotonic", return_value=100) as clock:
            for delay in (3, 6, 12, 24, 30, 30):
                self.assertTrue(self.cls._heartbeat(c, True)["need_resync"])
                self.assertFalse(self.cls._heartbeat(c, True)["need_resync"])
                self.assertEqual(c._resync_due, clock.return_value + delay)
                clock.return_value += delay
            clock.return_value -= 1
            c._force_resync_requested = True
            self.assertTrue(self.cls._heartbeat(c, True)["need_resync"])
            self.assertFalse(c._force_resync_requested)

    def test_invalid_or_overlapping_recovery(self):
        c = self.ctrl
        self.assertFalse(self.cls.resync_majsoul_messages(c, [{}, None, dict(method=" ")])["ok"])
        with c._resync_lock:
            result = self.cls.resync_majsoul_messages(c, [dict(method="test.round")])
            self.assertEqual(result["reason"], "resync_in_progress")
            self.assertFalse(self.cls._heartbeat(c, True)["need_resync"])
        c._restore_round.assert_not_called()
        c._restore_round.side_effect = OSError("interrupted")
        with self.assertRaises(OSError):
            self.cls.resync_majsoul_messages(c, [dict(method="test.round")])
        self.assertFalse(c._resync_lock.locked())
        self.assertTrue(c._relay_lost)
        c._restore_round.side_effect = None
        c._restore_round.return_value = dict(ok=True, kyoku_active=True)
        self.cls.resync_majsoul_messages(c, [dict(method="test.round")], state_only=True)
        self.assertFalse(c._relay_lost)
        self.assertEqual(c._relay_phase, "online")

    def test_heartbeat_during_disconnect_skips_stale_restart(self):
        c = self.ctrl
        c._record_anomaly.side_effect = lambda *args, **kw: self.cls._heartbeat(c, True)
        with patch("backend.monitor.time.monotonic", return_value=11):
            self.cls._check_transport(c)
        c.runtime.connect_majsoul.assert_not_called()
        self.assertEqual(c._relay_phase, "syncing")

    def test_duplicate_confirmation_and_start(self):
        from backend.monitor import MsgType
        c = self.ctrl
        for _ in range(3):
            self.cls.process_majsoul_message(c, dict(method=".lq.Lobby.matchGame", type=MsgType.Res, data={}))
        self.assertEqual(c._match_req_seq, 1)
        for _ in range(3):
            self.cls.process_majsoul_message(c, dict(method=".lq.NotifyMatchGameStart", data={}))
        self.assertEqual(c._auto_next_state["games_started"], 1)
        self.assertEqual(c._stats["auto_next_matches_started"], 1)
        self.assertEqual(c._auto_next_wake_event.set.call_count, 2)

    def test_start_scope_and_delay_cache(self):
        from backend.monitor import TrueRandomDelayController
        c = self.ctrl
        c.delay_controller = TrueRandomDelayController()
        c.config.execution_mode = "offline"
        c._delay_game = 0
        c._feedback_events = []
        c._auto_next_state.update(games_finished=0)
        for i in range(250):
            c._game_closed = False
            c._auto_next_state.update(active=True, phase="matching")
            c.delay_controller.sample_delay(kyoku_key=(i, 1))
            for _ in range(2):
                self.cls.process_majsoul_message(c, dict(method=".lq.NotifyMatchGameStart"))
            c._confirm_match_queue()
            self.assertFalse(c._match_queue_confirmed)
            for _ in range(2):
                self.cls.process_majsoul_message(c, dict(method=".lq.NotifyGameEndResult"))
            self.assertFalse(c.delay_controller._long_turns)
            self.assertFalse(c.delay_controller._long_counts_by_kyoku)
        self.assertEqual(c._auto_next_state["games_started"], 250)
        self.assertEqual(c._auto_next_state["games_finished"], 250)
        self.assertEqual(c.trigger_post_match_review.call_count, 250)
        self.assertLessEqual(len(c.delay_controller._samples_history), 64)

    def test_forced_refresh_waits_for_real_result(self):
        c = self.ctrl
        c._force_resync_requested = True
        with patch("backend.monitor.time.monotonic", return_value=100) as clock:
            self.assertTrue(self.cls._heartbeat(c, True)["need_resync"])
            self.assertFalse(self.cls._heartbeat(c, True)["need_resync"])
            self.assertEqual(c._relay_phase, "syncing")
            clock.return_value = 103
            self.assertTrue(self.cls._heartbeat(c, True)["need_resync"])

    def test_targeted_resolution(self):
        c = self.ctrl
        c._active_anomalies.update(auto_next_queue_timeout={}, unrelated={})
        c._auto_next_state["last_error"] = {"code": "unrelated"}
        c._confirm_match_queue()
        self.assertEqual(c._active_anomalies, {"unrelated": {}})
        self.assertEqual(c._auto_next_state["last_error"]["code"], "unrelated")

    def test_stop_keeps_live_thread_reference(self):
        c = self.ctrl
        pending = c._watcher_thread
        pending.is_alive.return_value = True
        c._exec_thread.is_alive.return_value = False
        c._auto_next_thread.is_alive.return_value = False
        self.cls.stop_game_watcher(c)
        self.assertIs(c._watcher_thread, pending)
        self.assertIsNone(c._exec_thread)
        self.assertIsNone(c._auto_next_thread)
        c._cancel_redo_timer.assert_called_once()
        c._invalidate_navigation_frame.assert_called_once()

    def test_reader_reaps_stalled_process(self):
        import subprocess
        from threading import RLock
        reader = vision._PersistentWinRtOcrWorker.__new__(vision._PersistentWinRtOcrWorker)
        reader._lock = RLock()
        reader._tmp_ps1_path = MagicMock()
        reader._proc = child = MagicMock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("test", .5), 0]
        with patch("backend.screen_vision.time.monotonic", return_value=55):
            reader._startup_failed()
        reader.close()
        self.assertIsNone(reader._proc)
        self.assertEqual(reader._restart_after, 60)
        child.kill.assert_called_once()
        self.assertEqual(child.wait.call_count, 2)
        child.stdin.close.assert_called_once()
        child.stdout.close.assert_called_once()


class Cycle(unittest.TestCase):
    def setUp(self):
        from backend.monitor import MonitorController
        self.run_cycle = MonitorController._run_auto_next_cycle
        self.ctrl = ctrl = MagicMock()
        ctrl._lock = Lock()
        ctrl._auto_next_state = dict(last_screen="dialog", last_confidence=.92)
        ctrl._active_anomalies = {}
        ctrl._resync_lock = Lock()
        for method in ("_confirm_match_queue", "_resolve_navigation_errors", "_mark_relay_ready"):
            getattr(ctrl, method).side_effect = getattr(MonitorController, method).__get__(ctrl)
        ctrl._auto_next_cancel = Event()
        ctrl._auto_next_match_started = False
        ctrl._match_start_seen = False
        ctrl._match_queue_confirmed = ctrl._match_queue_protocol_confirmed = False
        ctrl._auto_next_match_error = None
        ctrl._step_cancel_sleep.return_value = False
        ctrl._refresh_tier_eligibility_snapshot.return_value = {"selected_tier": "jade"}
        ctrl.config = SimpleNamespace(auto_next_enabled=True, auto_next_max_games=0,
                                      auto_next_players="4p", auto_next_round_mode="south")
        ctrl._vision_capture_and_analyze.return_value = (
            SimpleNamespace(screen="dialog", targets={}, details={}), None)

    def test_no_blind_click_on_timeout(self):
        for limit, severity in ((0, "warning"), (2, "error")):
            self.ctrl.config.auto_next_max_games = limit
            self.assertEqual(self.run_cycle(self.ctrl, "manual"), "max_steps")
            self.ctrl._auto_next_click.assert_not_called()
            log = self.ctrl._log_auto_next_error.call_args
            self.assertEqual(log.kwargs["severity"], severity)
            self.assertEqual(log.kwargs["details"]["last_screen"], "dialog")
            self.assertNotIn("已安全停止", log.args[1])

    def test_uncertain_mode_never_falls_back(self):
        ctrl = self.ctrl
        analysis = ctrl._vision_capture_and_analyze.return_value[0]
        analysis.screen = "mode_select"
        ctrl._step_cancel_sleep.return_value = True
        for target in (None, vision.VisionTarget("round_south_4p", 915, 380, .95, locked=True),
                       vision.VisionTarget("round_south_4p", 915, 380, .75, grounded=False)):
            analysis.targets = {"round_south_4p": target}
            self.assertEqual(self.run_cycle(ctrl, "manual"), "cancelled")
            ctrl._pick_target_click_args.assert_not_called()
            ctrl._auto_next_click.assert_not_called()
            ctrl._wait_for_queue_confirmation.assert_not_called()

    def test_failed_mode_click_skips_queue(self):
        ctrl = self.ctrl
        ctrl._vision_capture_and_analyze.return_value[0].screen = "mode_select"
        ctrl._vision_capture_and_analyze.return_value[0].targets["round_south_4p"] = (
            vision.VisionTarget("round_south_4p", 915, 380, .95))
        ctrl._pick_target_click_args.return_value = (915, 380, {})
        ctrl._auto_next_click.return_value = False
        ctrl._step_cancel_sleep.return_value = True
        self.assertEqual(self.run_cycle(ctrl, "manual"), "cancelled")
        ctrl._auto_next_click.assert_called_once()
        ctrl._wait_for_queue_confirmation.assert_not_called()
        self.assertEqual(ctrl._auto_next_state["phase"], "selecting_mode")

    def frame(self, screen, hwnd=11, **points):
        targets = {key: vision.VisionTarget(key, x, y, .95) for key, (x, y) in points.items()}
        return SimpleNamespace(screen=screen, targets=targets, details={}, locked_tiers=[]), dict(pid=23, hwnd=hwnd)

    def replay(self, *frames):
        ctrl = self.ctrl
        ctrl._vision_capture_and_analyze.side_effect = frames
        ctrl._step_cancel_sleep.side_effect = [False] * (len(frames) - 1) + [True]
        ctrl._pick_target_click_args.side_effect = lambda a, k, *args: (
            a.targets[k].x_1280, a.targets[k].y_720, {})
        ctrl._match_req_seq = 0
        ctrl._wait_for_queue_confirmation.return_value = False
        ctrl._auto_next_click.return_value = True
        self.assertEqual(self.run_cycle(ctrl, "manual"), "cancelled")
        return [c.args for c in ctrl._auto_next_click.call_args_list]

    def test_new_window_and_motion_reset_confirmation(self):
        frames = [self.frame("settlement", h, confirm=(x, 620), gift_box=(540, 480))
                  for h, x in [(11, 1000), (11, 1060), (12, 1061), (12, 1062)]]
        self.assertEqual(self.replay(*frames), [(1062, 620, "settlement_confirm")])

    def test_capture_gap_resets_confirmation(self):
        frame = self.frame("settlement", confirm=(1000, 620))
        self.assertEqual(self.replay(frame, (None, None), frame), [])

    def test_late_rematch_preempts_confirm(self):
        first = self.frame("settlement", confirm=(998, 618))
        second = self.frame("settlement", confirm=(999, 618), settlement_again=(745, 620))
        self.assertEqual(self.replay(first, second), [(745, 620, "settlement_again")])

    def test_recover_after_unknown_and_animation(self):
        frames = [self.frame("unknown")] * 3 + [self.frame("settlement")] * 7
        frames += [self.frame("wrong_submenu"), self.frame("wrong_submenu", back_btn=(105, 46))]
        self.assertEqual(self.replay(*frames), [(105, 46, "recovery_submenu_back_btn")])
        self.assertEqual(self.ctrl._log_auto_next_error.call_args_list[0].args[0],
                         "auto_next_unknown_screen_recovery")

    def test_loading_waits_and_exit_prompt_clicks_dismiss(self):
        dismiss_f = self.frame("dialog", dialog_dismiss=(756, 466))
        dismiss_f[0].details["dialog_text"] = "ゲームを終了しますか？ | はい | いいえ"
        frames = [self.frame("loading")] * 5 + [dismiss_f, dismiss_f]
        self.assertEqual(self.replay(*frames), [(756, 466, "dialog_dismiss")])
        self.ctrl._log_auto_next_error.assert_not_called()

    def test_scroll_only_outside_visible_cards(self):
        low = self.frame("tier_list", tier_copper=(810, 310), tier_silver=(830, 435))
        gap = self.frame("tier_list", tier_gold=(825, 305), tier_king=(832, 510))
        visible = self.frame("tier_list", tier_jade=(855, 442))
        self.assertEqual(self.replay(low, low, gap, visible), [(855, 442, "tier_jade")])
        self.ctrl._auto_next_scroll.assert_called_once_with(820, 372.5, -12, window_info=low[1])
        self.ctrl._auto_next_drag.assert_called_once_with(830, 435, 810, 310, window_info=low[1])

    def test_slow_transition_preserves_eligibility(self):
        ctrl = self.ctrl
        ctrl._vision_capture_and_analyze.return_value = self.frame("tier_list", tier_jade=(855, 442))
        ctrl._pick_target_click_args.return_value = (855, 442, {})
        ctrl._auto_next_click.side_effect = [False, True, True, True]
        self.assertEqual(self.run_cycle(ctrl, "manual"), "tier_no_transition")
        self.assertEqual(ctrl._auto_next_click.call_count, 4)
        ctrl._runtime_blocked_tiers.add.assert_not_called()

    def test_color_only_rematch_requires_stability(self):
        frames = [self.frame("settlement", settlement_again=(x, 650)) for x in (825, 864, 866)]
        for analysis, _ in frames:
            analysis.targets["settlement_again"].cv_method = "dual_settlement_blue_pill"
        self.assertEqual(self.replay(*frames), [(866, 650, "settlement_again")])

    def test_stable_disconnect_and_maintenance(self):
        for text, phase, delay in (("服务器连接超时", "reconnecting", 6), ("服务器维护", "maintenance_wait", 45)):
            with self.subTest(text=text):
                self.ctrl.reset_mock()
                frame = self.frame("dialog", dialog_confirm=(635, 445))
                frame[0].details["dialog_text"] = text
                self.assertEqual(self.replay(frame, frame), [(635, 445, "dialog_confirm")])
                self.assertEqual(self.ctrl._auto_next_state["phase"], phase)
                self.assertEqual(self.ctrl._step_cancel_sleep.call_args.args[0], delay)

    def test_dialog_change_does_not_reuse_button(self):
        frames = []
        for text in ["确认退出匹配对局", "确认退出匹配对局", "服务器维护", "重新连接"]:
            frame = self.frame("dialog", dialog_confirm=(630, 450))
            frame[0].details["dialog_text"] = text
            frames.append(frame)
        self.assertEqual(self.replay(*frames), [])

    def test_input_conflicts_cancel_without_repress(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        bridge = ctrl._get_interaction_bridge.return_value
        for error, message in (("Cursor moved: changed", "光标位置"),
                               ("Pointer busy: held", "按键被占用"),
                               ("Target lost foreground before mouse down", "失去焦点")):
            bridge.click_viewport_xy.reset_mock()
            bridge.click_viewport_xy.return_value = dict(ok=False, error=error)
            self.assertFalse(MonitorController._auto_next_click(ctrl, 100, 200, "confirm"))
            bridge.click_viewport_xy.assert_called_once()
            self.assertIn(message, ctrl._auto_next_state["last_action"])
            self.assertEqual(ctrl._log_auto_next_error.call_args.kwargs["details"]["result"]["error"], error)
        ctrl._auto_next_state["last_error"] = dict(code="auto_next_click_failed")
        bridge.click_viewport_xy.return_value = dict(ok=True)
        self.assertTrue(MonitorController._auto_next_click(ctrl, 100, 200, "confirm"))
        self.assertIsNone(ctrl._auto_next_state["last_error"])

    def test_rematch_warning_resolves_on_queue_receipt(self):
        ctrl = self.ctrl
        ctrl._auto_next_state["last_error"] = dict(code="auto_next_settlement_again_unconfirmed")
        ctrl._active_anomalies["unrelated"] = True
        ctrl._confirm_match_queue()
        self.assertIsNone(ctrl._auto_next_state["last_error"])
        self.assertTrue(ctrl._active_anomalies["unrelated"])

    def test_lobby_poll_cannot_acknowledge_new_queue(self):
        from backend.monitor import MonitorController, MsgType
        ctrl = self.ctrl
        ctrl._normalize_msg_type = MonitorController._normalize_msg_type
        ctrl._relay_lost = False
        ctrl._match_req_seq = 4
        ctrl.runtime.majsoul_bridge.feed_events.return_value = []
        for phase in ("idle", "navigating", "confirming_queue", "aborted"):
            ctrl._auto_next_state["phase"] = phase
            MonitorController.process_majsoul_message(ctrl, dict(
                method=".lq.Lobby.fetchCurrentMatchInfo", type=MsgType.Res,
                data={"in_match": True}))
            self.assertFalse(ctrl._match_queue_protocol_confirmed)
            self.assertEqual(ctrl._match_req_seq, 4)

    def test_queue_acceptance_cannot_send_game_actions(self):
        from unittest.mock import patch
        from backend import monitor
        with patch.object(monitor, "_QUEUE_CHECK_ONLY", True):
            cls = monitor.MonitorController
            self.assertFalse(cls._auto_next_click(self.ctrl, 1, 1, "ranked_entry"))
            self.assertFalse(cls._auto_next_scroll(self.ctrl, 1, 1, 1))
            self.assertFalse(cls._is_epoch_active(self.ctrl, None))
            result = cls._execute_real_actions(self.ctrl, [{"action":"discard"}], force_queue=True)
            self.assertFalse(result["executed"])
            self.assertTrue(result["skipped"])

    def test_request_and_response(self):
        from backend.monitor import MonitorController, MsgType
        ctrl = self.ctrl
        ctrl._normalize_msg_type = MonitorController._normalize_msg_type
        ctrl._relay_lost = False
        ctrl._match_req_seq = 4
        ctrl.runtime.majsoul_bridge.feed_events.return_value = []
        for kind in (MsgType.Req, MsgType.Res):
            msg = dict(method=".lq.Lobby.startUnifiedMatch", type=kind, data={})
            MonitorController.process_majsoul_message(ctrl, msg)
            self.assertEqual(ctrl._match_queue_protocol_confirmed, kind == MsgType.Res)
            self.assertEqual(ctrl._match_req_seq, 4 + int(kind == MsgType.Res))
        self.assertTrue(MonitorController._wait_for_queue_confirmation(ctrl, 4))
        self.assertEqual(ctrl._auto_next_state["queue_confirmed_by"], "protocol_telemetry")
        ctrl._vision_capture_and_analyze.assert_not_called()

    def test_preserve_tier_on_transient_error(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._auto_next_state["active_tier"] = "jade"
        ctrl._runtime_blocked_tiers = set()
        ctrl._stats = dict(auto_next_downgrades=0)
        MonitorController._handle_match_game_error(ctrl, {"message": "网络超时"})
        self.assertEqual(ctrl._runtime_blocked_tiers, set())
        MonitorController._handle_match_game_error(ctrl, {"message": "无法进入这个房间"})
        self.assertEqual(ctrl._runtime_blocked_tiers, {"jade"})

    def queue(self, *frames):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._match_req_seq = 6
        ctrl._match_queue_protocol_confirmed = ctrl._match_queue_confirmed = True
        ctrl._vision_capture_and_analyze.side_effect = list(frames) + [(None, None)] * 8
        return MonitorController._wait_for_queue_confirmation(ctrl, 6)

    def ticker(self, sec, hwnd=11, label=True):
        a, win = self.frame("matching", hwnd)
        a.details.update(bottom_left_timer_sec=sec, queue_label_visible=label, bottom_left_queue=True)
        return a, win

    def test_queue_confirmation_requires_continuity(self):
        self.assertFalse(self.queue(self.ticker(1), self.ticker(2, 12)))
        self.assertFalse(self.queue(self.ticker(1), (None, None), self.ticker(2)))
        self.assertFalse(self.queue(self.ticker(8), self.ticker(1), self.ticker(28)))
        self.assertFalse(self.queue(*[self.ticker(1)] * 8))
        self.assertFalse(self.queue(*[self.ticker(None, label=False)] * 8))
        self.assertTrue(self.queue(*[self.ticker(None)] * 3))
        self.assertTrue(self.queue(self.ticker(12), self.ticker(13)))
        self.assertEqual(self.ctrl._auto_next_state["queue_confirmed_by"], "bottom_left_timer_tick")

    def test_interrupted_confirmation_never_clicks_dialog(self):
        modal = self.frame("dialog", dialog_confirm=(644, 445))
        modal[0].details.update(dialog_text="维护中", bottom_left_timer_sec=3)
        self.assertFalse(self.queue(self.ticker(2), modal))
        self.ctrl._auto_next_click.assert_not_called()

    def test_lost_queue_requires_consecutive_frames(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._match_queue_protocol_confirmed = False
        ctrl._auto_next_wake_event.wait.return_value = False
        lobby = self.frame("lobby")
        ctrl._vision_capture_and_analyze.side_effect = [lobby, (None, None), lobby, lobby]
        MonitorController._wait_for_match_start_or_exit(ctrl, "排队")
        self.assertEqual(ctrl._vision_capture_and_analyze.call_count, 4)
        self.assertEqual(ctrl._auto_next_state["phase"], "navigating")
        self.assertEqual(ctrl._log_auto_next_error.call_args.args[0], "auto_next_queue_lost")

    def test_cancel_and_reconnect_interrupt_wait(self):
        from backend.monitor import MonitorController, MsgType
        ctrl = self.ctrl
        ctrl._normalize_msg_type = MonitorController._normalize_msg_type
        ctrl._relay_lost = False
        ctrl.runtime.majsoul_bridge.feed_events.return_value = []
        for method, phase in [("cancelMatch", "cancelled"), ("login", "navigating")]:
            ctrl._auto_next_state.update(queue_confirmed_by="protocol_telemetry", phase="matching")
            ctrl._match_queue_confirmed = ctrl._match_queue_protocol_confirmed = True
            def interrupt(timeout):
                MonitorController.process_majsoul_message(
                    ctrl, dict(method=".lq.Lobby." + method, type=MsgType.Res, data={}))
                return True
            ctrl._auto_next_wake_event.wait.side_effect = interrupt
            MonitorController._wait_for_match_start_or_exit(ctrl, "等待")
            self.assertEqual(ctrl._auto_next_state["phase"], phase)
            self.assertNotIn("queue_confirmed_by", ctrl._auto_next_state)
            self.assertFalse(ctrl._match_queue_protocol_confirmed)
            ctrl._vision_capture_and_analyze.assert_not_called()

    def test_queue_deadline_resets_state(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._auto_next_state.update(queue_confirmed_by="protocol_telemetry")
        ctrl._match_queue_confirmed = ctrl._match_queue_protocol_confirmed = True
        with patch("backend.monitor.time.monotonic", side_effect=[50, 651]):
            MonitorController._wait_for_match_start_or_exit(ctrl, "等待")
        self.assertEqual(ctrl._auto_next_state["phase"], "navigating")
        self.assertFalse(ctrl._match_queue_confirmed)
        self.assertNotIn("queue_confirmed_by", ctrl._auto_next_state)
        self.assertEqual(ctrl._log_auto_next_error.call_args.args[0], "auto_next_queue_timeout")

    def test_queue_obscured(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._auto_next_state.update(queue_confirmed_by="bottom_left_timer_tick")
        ctrl._auto_next_wake_event.wait.return_value = False
        ctrl._vision_capture_and_analyze.return_value = (None, None)
        MonitorController._wait_for_match_start_or_exit(ctrl, "等待")
        self.assertEqual(ctrl._vision_capture_and_analyze.call_count, 3)
        self.assertNotIn("queue_confirmed_by", ctrl._auto_next_state)
        ctrl._auto_next_click.assert_not_called()

    def test_window_changed_mid_capture(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._capture_navigation_frame.side_effect = lambda **kw: MonitorController._capture_navigation_frame(ctrl, **kw)
        ctrl._invalidate_navigation_frame.side_effect = lambda: MonitorController._invalidate_navigation_frame(ctrl)
        win = dict(pid=22, hwnd=5, detected=True, client_rect=(20, 30, 1280, 720))
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        ctrl.vision_recognizer.analyze_screen_state.return_value = SimpleNamespace(
            screen="lobby", confidence=.95, details={"cv_calibration": {"valid": True}})
        pair = (frame, frame, {"client_size": (1280, 720)})
        new = dict(win, hwnd=8)
        with patch("backend.monitor.detect_game_window", side_effect=[win, win, win, new, new, new]), \
             patch("backend.monitor.enrich_window_info", side_effect=lambda info: info), \
             patch("backend.monitor.capture_window_client_rgb_detail", return_value=pair):
            probe = MonitorController._vision_capture_and_analyze
            self.assertEqual(probe(ctrl)[0].screen, "lobby")
            self.assertTrue(ctrl._last_cv_calibration)
            self.assertIsNone(probe(ctrl)[0])
            self.assertIsNone(ctrl._last_cv_calibration)
            self.assertIsNone(ctrl._last_probe_frame_rgb)
            self.assertEqual(probe(ctrl)[1]["hwnd"], 8)
            self.assertEqual(ctrl.runtime.real_executor._get_cv_locator.call_count, 2)

    def test_resize_resets_confirm_and_queue(self):
        first = self.frame("settlement", confirm=(940, 655))
        second = self.frame("settlement", confirm=(940, 655))
        first[1]["client_rect"] = (0, 0, 1280, 720)
        second[1]["client_rect"] = (0, 0, 1920, 1080)
        self.assertEqual(self.replay(first, second), [])
        q = continuation.QueueEvidence()
        self.assertIsNone(q.observe(self.ticker(10)[0], first[1]))
        self.assertIsNone(q.observe(self.ticker(11)[0], second[1]))
        self.assertEqual(q.observe(self.ticker(12)[0], second[1]), "bottom_left_timer_tick")

    def test_window_loss_and_cancel(self):
        ctrl = self.ctrl
        ctrl._last_window_probe_issue = {"message": "不可用"}
        ctrl._vision_capture_and_analyze.return_value = (None, None)
        self.assertEqual(self.run_cycle(ctrl, "manual"), "window_gone")
        self.assertEqual(ctrl._vision_capture_and_analyze.call_count, 7)
        self.assertEqual(ctrl._log_auto_next_error.call_count, 2)
        ctrl._step_cancel_sleep.return_value = True
        self.assertEqual(self.run_cycle(ctrl, "manual"), "cancelled")
        ctrl._auto_next_click.assert_not_called()

    def test_explicit_enable_after_manual_stop(self):
        from backend.monitor import MonitorController
        c = self.ctrl
        c._auto_next_thread = None
        c._guard_stopped.return_value = False
        c._auto_next_cancel.set()
        c._auto_next_state.update(phase="aborted", abort_reason="hud_manual_abort")
        configure = MonitorController.configure_continuation
        configure(c, {"auto_next_max_games": 0})
        self.assertTrue(c._auto_next_cancel.is_set())
        c._auto_next_state["cancel_pending"] = True
        with self.assertRaises(ValueError):
            configure(c, {"auto_next_enabled": True})
        self.assertTrue(c._auto_next_cancel.is_set())
        c._auto_next_state["cancel_pending"] = False
        configure(c, {"auto_next_enabled": True})
        self.assertFalse(c._auto_next_cancel.is_set())
        self.assertEqual(c._auto_next_state["phase"], "idle")

    def test_manual_lobby_recovers_transient_io(self):
        from backend.monitor import MonitorController
        c = self.ctrl
        c.input_allowed.return_value = True
        c._run_auto_next_cycle.side_effect = [TimeoutError("window"), "matched"]
        MonitorController._run_auto_next_loop(c, "manual_lobby")
        self.assertEqual(c._run_auto_next_cycle.call_count, 2)
        c._step_cancel_sleep.assert_called_once_with(6)

    def test_forever_backoff_and_recovery(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._run_auto_next_cycle.side_effect = ["window_gone"] * 6 + ["max_steps", "matched"]
        MonitorController._run_auto_next_loop(ctrl, "manual")
        self.assertEqual([c.args[0] for c in ctrl._step_cancel_sleep.call_args_list], [6,12,24,48,60,60,6])
        self.assertFalse(ctrl._auto_next_state["active"])
        ctrl._runtime_blocked_tiers.clear.assert_not_called()

    def test_disable_during_backoff(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._run_auto_next_cycle.return_value = "window_gone"
        def disable(delay):
            ctrl.config.auto_next_enabled = False
            return False
        ctrl._step_cancel_sleep.side_effect = disable
        MonitorController._run_auto_next_loop(ctrl, "manual")
        ctrl._run_auto_next_cycle.assert_called_once_with("manual")
        ctrl._step_cancel_sleep.assert_called_once_with(6)

    def test_transient_capture_error(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._capture_navigation_frame.side_effect = OSError("window gone")
        self.assertEqual(MonitorController._vision_capture_and_analyze(ctrl), (None, None))
        self.assertEqual(ctrl._last_window_probe_issue["reason"], "capture_transient")
        ctrl._invalidate_navigation_frame.assert_called_once()

    def test_game_end_is_idempotent(self):
        from backend.monitor import MonitorController
        from threading import RLock
        ctrl = self.ctrl
        ctrl._lock = RLock()
        ctrl._game_closed = False
        ctrl._relay_lost = False
        ctrl.config.execution_mode = "offline"
        ctrl._auto_next_state.update(games_started=9, games_finished=8, abort_reason="hud_manual_abort",
                                     queue_confirmed_by="matching_overlay", cancel_pending=True)
        ctrl._auto_next_cancel.set()
        ctrl._match_queue_confirmed = ctrl._match_queue_protocol_confirmed = True
        ctrl._latest_operation_list = ["old"]
        ctrl._runtime_blocked_tiers = {"jade"}
        ctrl._reset_game_navigation.side_effect = lambda: MonitorController._reset_game_navigation(ctrl)
        ctrl._invalidate_navigation_frame.side_effect = lambda: MonitorController._invalidate_navigation_frame(ctrl)
        for method in (".lq.NotifyGameEndResult", ".lq.NotifyGameTerminate"):
            MonitorController.process_majsoul_message(ctrl, dict(method=method, data={}))
        self.assertEqual(ctrl._auto_next_state["games_finished"], 9)
        self.assertEqual(ctrl._auto_next_state["games_started"], 9)
        self.assertEqual(ctrl._auto_next_state["abort_reason"], "hud_manual_abort")
        self.assertTrue(ctrl._auto_next_cancel.is_set())
        self.assertNotIn("queue_confirmed_by", ctrl._auto_next_state)
        self.assertFalse(ctrl._runtime_blocked_tiers)
        self.assertFalse(ctrl._match_queue_confirmed)
        self.assertFalse(ctrl._latest_operation_list)
        ctrl.trigger_post_match_review.assert_called_once()
        ctrl.delay_controller.clear_all.assert_called_once()

    def test_automatic_trigger_cannot_undo_manual_stop(self):
        from backend.monitor import MonitorController
        ctrl = self.ctrl
        ctrl._auto_next_cancel.set()
        ctrl._auto_next_state.update(abort_reason="manual_abort")
        for trigger in ("NotifyGameEndResult", "watcher_resume", "reconnect_recovery"):
            result = MonitorController.start_auto_next_sequence(ctrl, trigger=trigger, require_enabled=True)
            self.assertEqual(result["reason"], "manual_abort")
        self.assertTrue(ctrl._auto_next_cancel.is_set())

    def test_jp_reserved_queue_wins_over_list(self):
        rec = vision.WindowVisionRecognizer(use_ocr=False)
        f = np.zeros((720, 1280, 3), dtype=np.uint8)
        for label in ("予約中", "预约中", "预約中", "予约中"):
            a = rec.analyze_screen_state(f, expected_phase="selecting_mode",
                ocr_lines=[line(label, 63, 687), line("四人東", 930, 264), line("四人南", 930, 376)])
            self.assertEqual(a.screen, "matching")
            self.assertFalse(a.targets)
            self.assertTrue(a.details["bottom_left_queue"])

    def test_reservation_panel_needs_cross_to_cancel(self):
        f = np.zeros((720, 1280, 3), dtype=np.uint8)
        f[596:708,17:360] = [61,65,96]
        f[678:695:2,34:92] = [80,230,110]
        f[678:695:2,140:190] = 225
        f[620:644:2,45:245] = 220
        self.assertEqual(vision._reservation_panel(f), (True,None))
        for k in range(-9,10):
            for sign in (-1,1):
                f[632+k,315+k*sign:320+k*sign] = [119,123,135]
        detected, xy = vision._reservation_panel(f)
        self.assertTrue(detected)
        self.assertLess(abs(xy[0]-317)+abs(xy[1]-632), 4)

    def test_cancel_pending_requires_stable_same_window(self):
        from backend.monitor import MonitorController
        ctrl=self.ctrl
        ctrl._auto_next_state.update(active=False,cancel_pending=True)
        ctrl._guard_stopped.return_value=False
        ctrl._match_req_seq=2
        buttons=dict(round_east_4p=(930,264),round_south_4p=(930,376))
        a=self.frame("mode_select",11,**buttons)
        b=self.frame("mode_select",12,**buttons)
        check=MonitorController._recheck_stopped_queue
        with patch("backend.monitor.time.sleep"):
            for second in (b,self.ticker(1),(None,None)):
                ctrl._vision_capture_and_analyze.side_effect=[a,second]
                self.assertFalse(check(ctrl))
                self.assertTrue(ctrl._auto_next_state["cancel_pending"])
            ctrl._vision_capture_and_analyze.side_effect=[a,a]
            self.assertTrue(check(ctrl))
            self.assertFalse(ctrl._auto_next_state["cancel_pending"])
        ctrl._auto_next_click.assert_not_called()

    def test_manual_abort(self):
        self.ctrl._auto_next_cancel.set()
        self.assertEqual(self.run_cycle(self.ctrl, "manual"), "cancelled")
        self.ctrl._vision_capture_and_analyze.assert_not_called()
        self.ctrl._auto_next_click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
