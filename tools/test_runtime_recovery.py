"""Run as a separate process. No listener, installed profile or game window required."""
import asyncio
from concurrent.futures import Future
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1] / "consumer-runtime"
sys.path[:0] = [str(ROOT), str(ROOT / "vendor")]
from backend import service_health as health


def setUpModule():
    global server, monitor, rt, app, monitor_routes
    home = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(home.cleanup)
    env = patch.dict(os.environ, dict(MAHJONGTECH_HOME=home.name, RIICHI_PROFILE="test", RIICHI_AUTO_HUD="0",
                                      RIICHI_MODELS=home.name + "/models", MODELS_DIR=home.name + "/models",
                                      REPLAYS_DIR=home.name + "/replays", RELAY_DATA=home.name + "/relay"))
    env.start()
    unittest.addModuleCleanup(env.stop)
    from backend import majsoul_adapter as adapter
    for name in ("detect_game_window", "get_game_window_info"):
        fake = patch.object(adapter, name, return_value=dict(hwnd=0, pid=0, detected=False, visible=False, title=""))
        fake.start()
        unittest.addModuleCleanup(fake.stop)
    from backend import server, monitor
    app = server.app
    rt = app.state.runtime
    monitor_routes = monitor.build_monitor_router(rt, AsyncMock()).routes
    if rt.profile != "test" or rt.monitor.config.execution_mode != "simulation":
        raise RuntimeError("Isolation required")
    unittest.addModuleCleanup(rt.monitor.mortal_client.shutdown)


def route(path):
    routes = monitor_routes if path.startswith("/api/monitor/") else app.routes
    method = "GET" if path == "/api/health" else "POST"
    return next(r.endpoint for r in routes if getattr(r, "path", "") == path and method in r.methods)


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"
        self.mon = object.__new__(monitor.MonitorController)
        self.mon.config = monitor.MonitorConfig()
        self.mon.config_path = self.path
        self.mon._lock = threading.RLock()
        self.mon._config_error = None
        self.mon._saved_config = {}

    def test_no_empty_broad_exceptions_in_backend(self):
        import ast
        failures = []
        for path in sorted((ROOT / "backend").glob("*.py")):
            if path.name.startswith("test_"):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                if not isinstance(node, ast.ExceptHandler):
                    continue
                if node.type is None or getattr(node.type, "id", None) in ("Exception", "BaseException"):
                    if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                        failures.append(f"{path.name}:{node.lineno}")
        self.assertEqual(failures, [])

    def test_faults_bounded_and_redacted(self):
        history = health.FaultHistory()
        with self.assertLogs(health.__name__) as logs:
            for _ in range(100):
                history.record("save", OSError("private"))
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("private", str(logs.output) + str(history.snapshot()))
        history.recovered("save")
        state = history.snapshot()["save"]
        self.assertTrue(state["recovery_observed"])
        self.assertEqual(state["count"], 100)
        with self.assertLogs(health.__name__):
            for i in range(100):
                history.record(str(i), ValueError())
        self.assertEqual(len(history.snapshot()), 64)

    def test_bad_config_preserved_and_retry(self):
        old = self.mon.config.random_delay_enabled
        for raw in ("{", "[]", '{"epsilon": "nan"}', json.dumps(
                dict(random_delay_enabled=not old, auto_next_max_games="bad"))):
            self.path.write_text(raw)
            self.mon._load_persisted_config()
            self.assertEqual(self.mon._config_error, "read_failed")
            self.assertEqual(self.mon.config.random_delay_enabled, old)
            self.mon._save_persisted_config()
            self.assertEqual(self.path.read_text(), raw)
        self.path.write_text('{"auto_next_enabled":"false","auto_next_max_games":0,"extra":9}', encoding="utf-8-sig")
        self.mon._load_persisted_config()
        self.assertFalse(self.mon.config.auto_next_enabled)
        self.mon._save_persisted_config()
        self.assertIsNone(self.mon._config_error)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((data["extra"], data["auto_next_max_games"]), (9, 0))

    def test_legacy_missing_and_broken_settings_always_start_read_only(self):
        legacy = dict(execution_mode="real", default_execution_mode="real", auto_switch_real_on_game=True,
                      auto_next_enabled=True, record_training_data=True)
        self.mon.runtime = Mock()
        for raw in (None, "{", "[]", json.dumps(legacy)):
            if raw is not None:
                self.path.write_text(raw)
            self.mon.config = monitor.MonitorConfig(**legacy)
            self.mon._load_persisted_config()
            with patch.object(monitor, "enrich_window_info", return_value=dict(detected=True, hwnd=123)):
                result = self.mon.maybe_auto_switch_real_mode({})
            self.assertFalse(result["switched"])
            self.assertFalse(self.mon.input_allowed())
            self.assertEqual((self.mon.config.execution_mode, self.mon.config.default_execution_mode),
                             ("simulation", "simulation"))
            self.assertFalse(self.mon.config.auto_switch_real_on_game)
            self.assertFalse(self.mon.config.auto_next_enabled)
            self.assertFalse(self.mon.config.record_training_data)
        self.mon.config = monitor.MonitorConfig(**legacy)
        self.mon._save_persisted_config()
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["execution_mode"], "simulation")
        self.assertEqual(saved["default_execution_mode"], "simulation")
        for key in ("auto_switch_real_on_game", "record_training_data", "auto_next_enabled"):
            self.assertFalse(saved[key])

    def test_collection_flags_and_pending_samples(self):
        home = self.path.parent
        relay = home / "relay"
        relay.mkdir()
        settings = home / "settings.json"
        flags = relay / "skin-flags.json"
        samples = monitor.TrainingDataRecorder(home / "samples")
        self.assertFalse(samples.enabled)
        with patch.dict(os.environ, MAHJONGTECH_HOME=str(home), RELAY_DATA=str(relay)):
            self.assertFalse(monitor.replay_collection_enabled())
            flags.write_text('{"base":{"collect_replays":true}}')
            self.assertTrue(monitor.replay_collection_enabled())
            for raw in ("{", "[]", '{"collect_replays":"true"}', '{"collect_replays":false}'):
                settings.write_text(raw)
                self.assertFalse(monitor.replay_collection_enabled())
                with self.assertRaises(ValueError):
                    self.mon.update_config({"record_training_data": True})
            settings.write_text('{"collect_replays":true}')
            samples.set_config(enabled=True)
            samples._pending_samples.append({"id": 1})
            samples.set_config(enabled=False, output_dir=home / "other")
            samples.set_config(enabled=True)
            self.assertEqual(samples.flush_pending(), 0)
            samples._pending_samples.append({"id": 2})
            flags.write_text('{"base":{"collect_replays":false}}')
            self.assertEqual(samples.on_kyoku_end(), 0)
            self.assertFalse(samples._pending_samples)
            self.assertFalse(list(home.rglob("*.jsonl")))
            flags.write_text('{"base":{"collect_replays":true}}')
            samples._pending_samples.append({"id": 3})
            self.assertEqual(samples.flush_pending(), 1)
            sample = next(home.rglob("*.jsonl"))
            self.assertEqual(json.loads(sample.read_text())["id"], 3)

    def test_live_review_respects_opt_out_and_never_uses_older_replays(self):
        self.mon.runtime = Mock(replays_dir=self.path.parent)
        self.mon._review_triggered_for_game = False
        self.mon._match_mjai_events = [{"type": "start_game"}]
        self.path.write_text('{"older": "' + "x" * 120 + '"}')
        with patch.object(monitor, "replay_collection_enabled", return_value=False), \
             patch.object(monitor.tempfile, "TemporaryDirectory") as temp:
            self.assertEqual(self.mon.trigger_post_match_review(force=True)["reason"], "collection_disabled")
            temp.assert_not_called()
        with patch.object(monitor, "replay_collection_enabled", return_value=True):
            result = self.mon.trigger_post_match_review(force=True, async_run=False)
            self.assertEqual(result["reason"], "incomplete_game")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_live_review_cleaned_up_on_success_failure_and_opt_out(self):
        self.mon.runtime = Mock(replays_dir=self.path.parent)
        self.mon.state_engine = Mock(hero_seat=1)
        self.mon._stats = dict(auto_reviews_triggered=0, auto_reviews_succeeded=0, auto_reviews_failed=0)
        self.mon._review_triggered_for_game = False
        self.mon._match_mjai_events = [{"type": kind} for kind in
                                       ("start_game", "start_kyoku", "dahai", "end_kyoku")]
        analyzer = Mock()
        with patch.dict(sys.modules, {"evaluation.rating.analyzer": analyzer}):
            with patch.object(monitor, "replay_collection_enabled", side_effect=[True, False]):
                result = self.mon.trigger_post_match_review(force=True, async_run=False)
                self.assertEqual(result["reason"], "collection_disabled")
                analyzer.analyze_replay_rating.assert_not_called()
            for fail in (False, True):
                contents = []
                def analyze(path, *args):
                    contents.extend(json.loads(x) for x in path.read_text().splitlines())
                    if fail:
                        raise ValueError("failed")
                    return {"grade": "A"}
                analyzer.analyze_replay_rating.side_effect = analyze
                with patch.object(monitor, "replay_collection_enabled", return_value=True):
                    result = self.mon.trigger_post_match_review(force=True, async_run=False)
                self.assertEqual(result["ok"], not fail)
                self.assertEqual(contents, self.mon._match_mjai_events + [{"type": "end_game"}])
                self.assertFalse(analyzer.analyze_replay_rating.call_args.args[0].exists())
                self.assertIsNone(result["replay_file"])
                self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_replace_error_and_retry(self):
        self.path.write_text("{}")
        with patch("os.replace", side_effect=PermissionError()):
            self.mon._save_persisted_config()
        self.assertEqual(self.mon._config_error, "write_failed")
        self.assertEqual(self.path.read_text(), "{}")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.mon._save_persisted_config()
        self.assertIsNone(self.mon._config_error)
        self.assertIn("strategy", json.loads(self.path.read_text(encoding="utf-8")))

    @unittest.skipUnless(os.name == "nt", "Windows create-only publication")
    def test_create_only_without_hardlinks(self):
        dest = self.path.with_name("exclusive.json")
        with patch("os.link", side_effect=PermissionError("hard links unavailable")):
            health.atomic_text(dest, "first", create_only=True)
            with self.assertRaises(FileExistsError):
                health.atomic_text(dest, "second", create_only=True)
        self.assertEqual(dest.read_bytes(), b"first")
        self.assertEqual(list(dest.parent.glob("exclusive.json.*.tmp")), [])

    def test_migration_no_overwrite(self):
        dest = self.path.with_name("target.json")
        self.path.write_text("{")
        with self.assertRaises(ValueError):
            health.migrate_json(self.path, dest)
        self.assertFalse(dest.exists())
        self.path.write_text('{"old":1}', encoding="utf-8-sig")
        health.migrate_json(self.path, dest)
        self.path.write_text("{}")
        health.migrate_json(self.path, dest)
        self.assertEqual(json.loads(dest.read_text()), {"old": 1})

    def test_damaged_legacy_settings_are_backed_up_and_boot_read_only(self):
        import hashlib
        for name, damaged in (("monitor_config.json", b"\xef\xbb\xbf{"),
                              ("hud_preferences.json", b"[42]"), ("hud_preferences.test.json", b"\xff")):
            source = self.path.with_name(name)
            dest = self.path.parent / "home" / name
            source.write_bytes(damaged)
            server._migrate_legacy_settings(source, dest, "test.migrate")
            backup = dest.with_name(f"{dest.stem}.corrupt-{hashlib.sha256(damaged).hexdigest()[:16]}.bak")
            self.assertEqual(backup.read_bytes(), damaged)
            self.assertEqual(source.read_bytes(), damaged)
            result = json.loads(dest.read_text(encoding="utf-8"))
            if name == "monitor_config.json":
                self.assertEqual(result, dict(execution_mode="simulation", default_execution_mode="simulation",
                                              auto_switch_real_on_game=False, auto_next_enabled=False,
                                              record_training_data=False))
                self.mon.config_path = dest
                self.mon._load_persisted_config()
                self.assertIsNone(self.mon._config_error)
                self.assertFalse(self.mon.input_allowed())
            else:
                self.assertEqual(result, {})
            dest.unlink()
            server._migrate_legacy_settings(source, dest, "test.migrate")
            self.assertEqual(list(dest.parent.glob(dest.stem + ".corrupt-*.bak")), [backup])
            self.assertEqual(json.loads(dest.read_text(encoding="utf-8")), result)
            dest.write_text('{"user":1}')
            server._migrate_legacy_settings(source, dest, "test.migrate")
            self.assertEqual(json.loads(dest.read_text()), {"user": 1})

    def test_legacy_settings_never_overwrite_conflicting_backup(self):
        import hashlib
        dest = self.path.with_name("monitor_config.json")
        self.path.write_bytes(b"{")
        backup = dest.with_name(f"monitor_config.corrupt-{hashlib.sha256(b'{').hexdigest()[:16]}.bak")
        backup.write_bytes(b"other")
        server._migrate_legacy_settings(self.path, dest, "test.migrate")
        self.assertFalse(dest.exists())
        self.assertEqual(self.path.read_bytes(), b"{")
        self.assertEqual(backup.read_bytes(), b"other")
        self.path.write_text('{"strategy":"balanced"}')
        server._migrate_legacy_settings(self.path, dest, "test.migrate")
        self.assertEqual(json.loads(dest.read_text()), {"strategy": "balanced"})

    def test_desktop_stop_pipe_latches_before_scheduling_cleanup(self):
        from control.execution_guard.guard import ExecutionGuard
        for message in (b"", b"?", b"!"):
            read_fd, write_fd = os.pipe()
            with os.fdopen(read_fd, "rb") as source:
                with os.fdopen(write_fd, "wb") as sink:
                    sink.write(message)
                dummy = Mock()
                guard = dummy.router.execution_guard = ExecutionGuard()
                closing = threading.Event()
                callback = Mock()
                def schedule(fn):
                    self.assertTrue(closing.is_set())
                    self.assertTrue(guard.is_stopped)
                    self.assertIs(fn, callback)
                dummy._event_loop.call_soon_threadsafe.side_effect = schedule
                server._watch_desktop_pipe(dummy, source.fileno(), closing, callback)
                self.assertEqual(guard.is_stopped, message == b"!")
                self.assertEqual(closing.is_set(), message == b"!")
                self.assertEqual(dummy._event_loop.call_soon_threadsafe.called, message == b"!")

    def test_gold_only_and_malformed_items(self):
        mon = self.mon
        mon._account_rank_cache_path = self.path
        mon._hero_level_id, mon._hero_level3_id, mon._hero_gold = 10101, 20101, 8
        mon._runtime_blocked_tiers = {"blocked"}
        mon._refresh_tier_eligibility_snapshot = Mock(return_value={})
        mon._record_trace = Mock()
        data = {"update": {"level": {"id": "wrong"}, "numerical": [
            {"id": "bad"}, {"id": 100002, "final": 0}]}}
        with patch.object(monitor, "atomic_text", side_effect=OSError()):
            mon._ingest_account_rank_payload(data)
        self.assertTrue(mon._rank_cache_dirty)
        mon._ingest_account_rank_payload(data)
        self.assertFalse(mon._rank_cache_dirty)
        self.assertEqual(mon._runtime_blocked_tiers, {"blocked"})
        self.assertEqual(json.loads(self.path.read_text())["hero_gold"], 0)
        self.assertEqual(mon._hero_level_id, 10101)
        mon._ingest_account_rank_payload({"level3": {"id": "20201"}})
        self.assertEqual(mon._hero_level3_id, 20201)
        self.assertFalse(mon._runtime_blocked_tiers)

    def test_bad_patch_never_changes_mode_or_writes(self):
        with patch.object(rt.monitor, "_save_persisted_config") as save:
            for invalid in (dict(auto_next_players="5p"), dict(mortal_timeout_sec=float("nan")),
                            dict(strategy="missing"), dict(hero_seat=9), dict(training_data_dir="")):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    rt.monitor.update_config(dict(execution_mode="real", **invalid))
                self.assertEqual(rt.monitor.config.execution_mode, "simulation")
            save.assert_not_called()

    def test_failed_warmup_does_not_commit_mode_or_endpoint(self):
        mon = self.mon
        mon.mortal_client = Mock()
        mon.mortal_client.set_live_model.side_effect = ValueError("not ready")
        old = (mon.config.mortal_url, mon.config.mortal_timeout_sec)
        def apply(url, timeout):
            mon.config.mortal_url, mon.config.mortal_timeout_sec = url, timeout
        with patch.object(mon, "_apply_model_endpoint", side_effect=apply) as switch, self.assertRaises(ValueError):
            mon.update_config(dict(live_model_id="offline", execution_mode="real",
                                   mortal_timeout_sec=old[1] + 1))
        self.assertEqual(switch.call_count, 2)
        self.assertEqual((mon.config.mortal_url, mon.config.mortal_timeout_sec), old)
        self.assertEqual(mon.config.execution_mode, "simulation")
        self.assertFalse(self.path.exists())

    def test_valid_multi_setting_patch_writes_once(self):
        self.mon.delay_controller = Mock()
        self.mon._runtime_blocked_tiers = set()
        self.mon._refresh_tier_eligibility_snapshot = Mock()
        self.mon._auto_next_state = {}
        with patch.object(monitor, "atomic_text", wraps=health.atomic_text) as write:
            config = self.mon.update_config(dict(random_delay_enabled=False, auto_next_players="3p",
                auto_next_round_mode="hanchan", auto_next_tier="highest", auto_next_max_games=0))
            write.assert_called_once()
        self.assertEqual((config["auto_next_round_mode"], config["auto_next_tier"]), ("south", "auto_highest"))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf8"))["auto_next_max_games"], 0)

    def test_delivery_failure_aborts_before_dispatch(self):
        executor = Mock()
        executor.interaction.set_background_mode.side_effect = OSError()
        self.mon.runtime = Mock(real_executor=executor)
        with patch.object(monitor, "detect_game_window", return_value={}), \
             patch.object(monitor, "enrich_window_info", return_value={}), self.assertRaises(RuntimeError):
            self.mon._dispatch_timed([], timing={}, force_queue=True)
        executor.dispatch_command.assert_not_called()

    def test_preferences_and_replay_write_failure(self):
        dummy = object.__new__(server.ConsumerRuntime)
        dummy.profile = "default"
        dummy._lock = threading.RLock()
        self.path.write_text("{")
        with patch.object(server, "PREFS_PATH", self.path):
            dummy._load_user_prefs()
            self.assertFalse(dummy._save_user_prefs())
            self.assertEqual(self.path.read_text(), "{")
        dummy.game_mode, dummy.seed, dummy.last_replay_file = "east", 1, "old"
        dummy.env = Mock()
        dummy.env.export_mjai_jsonl.return_value = "{}"
        with patch.object(server, "replay_collection_enabled", return_value=False):
            dummy._save_finished_replay()
            dummy.env.export_mjai_jsonl.assert_not_called()
            self.assertIsNone(dummy.last_replay_file)
        with patch.object(server, "REPLAYS_DIR", self.path.parent), \
             patch.object(server, "replay_collection_enabled", return_value=True):
            with patch.object(server, "atomic_text", side_effect=OSError()):
                dummy._save_finished_replay()
            self.assertIsNone(dummy.last_replay_file)
            dummy._save_finished_replay()
            self.assertTrue(Path(dummy.last_replay_file).is_file())

    def test_push_failure_and_recovery(self):
        dummy = object.__new__(server.ConsumerRuntime)
        dummy._event_loop = Mock()
        dummy._hud_retry = threading.Event()
        dummy._event_loop.is_closed.return_value = False
        dummy._push_fn = AsyncMock()
        with patch.object(asyncio, "run_coroutine_threadsafe", side_effect=RuntimeError()):
            dummy.notify_hud_push()
        for failed in (True, False):
            future = Future()
            def schedule(coro, loop):
                coro.close()
                return future
            with patch.object(asyncio, "run_coroutine_threadsafe", side_effect=schedule):
                dummy.notify_hud_push()
            if failed:
                future.set_exception(ValueError())
            else:
                future.set_result(None)
            self.assertEqual(health.faults.snapshot()["server.hud_push"]["recovery_observed"], not failed)


class Dependencies(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_calibration_preserves_last_good_file_and_reloads(self):
        from backend import majsoul_adapter as adapter
        path = self.root / "coords.json"
        with patch.object(adapter, "_COORD_OFFSETS_CACHE", None):
            default = adapter.load_coord_offsets(path)
            self.assertEqual(json.loads(path.read_text(encoding="utf8")), default)
            adapter.save_coord_offsets(dict(fit_mode="stretch"), path)
            path.write_text("{")
            os.utime(path, (1, 1))
            self.assertEqual(adapter.load_coord_offsets(path)["fit_mode"], "stretch")
            self.assertEqual(path.read_text(), "{")
            path.write_text('{"fit_mode":"proportional"}')
            os.utime(path, (2, 2))
            self.assertEqual(adapter.load_coord_offsets(path)["fit_mode"], "proportional")
            self.assertTrue(health.faults.snapshot()["window.calibration_read"]["recovery_observed"])

    def test_preferences_invalid_external_edit_does_not_replace_last_good(self):
        from backend.hud_prefs import HudPreferencesStore
        path = self.root / "hud.json"
        path.write_text('{"hud_style":"ink"}')
        prefs = HudPreferencesStore(path)
        path.write_text("[]")
        os.utime(path, (1, 1))
        self.assertEqual(prefs.get()["hud_style"], "ink")
        path.write_text('{"hud_style":"classic"}')
        os.utime(path, (2, 2))
        self.assertEqual(prefs.get()["hud_style"], "classic")

    def test_invalid_model_manifest_can_fall_back(self):
        from backend import live_engine_router as engines
        child = self.root / "engine"
        child.mkdir()
        (child / "model.json").write_text('{"id":"local","players":"bad","runnable":true}')
        (child / "manifest.json").write_text('{"id":"local","players":4,"runnable":true}')
        with patch.object(engines, "_MODELS_ROOT", self.root):
            result = rt.monitor.mortal_client._fallback_catalog()
        self.assertIn("local", [row["id"] for row in result["models"]])

    def test_skin_refresh_commits_only_after_success(self):
        from backend.skin_profiles import SkinProfileManager
        path = self.root / "1.json"
        path.write_text("{")
        with patch.object(SkinProfileManager, "_RELAY_ACCOUNT_DIR", self.root):
            manager = SkinProfileManager()
            self.assertIsNone(manager._acct_path)
            path.write_text('{"commonviews":{"views":[{"values":[]}]}}')
            manager.refresh_from_relay_account()
            self.assertEqual(manager._acct_path, path)

    def test_partial_capture_still_releases_window_dc(self):
        from backend import screen_vision as vision
        gui, mfc, memory, bmp = Mock(), Mock(), Mock(), Mock()
        memory.SelectObject.side_effect = RuntimeError()
        memory.DeleteDC.side_effect = RuntimeError()
        vision._release_capture(gui, 1, 2, mfc, memory, bmp, Mock())
        gui.DeleteObject.assert_called_once()
        mfc.Detach.assert_called_once()
        gui.ReleaseDC.assert_called_once_with(1, 2)

    @unittest.skipUnless(os.name == "nt", "Windows GDI")
    def test_bitmap_initialization_failure_releases_earlier_handles(self):
        from backend import screen_vision as vision
        mock = Mock()
        mock.user32.GetDC.return_value = 12
        mock.gdi32.CreateCompatibleDC.return_value = 13
        mock.gdi32.CreateCompatibleBitmap.side_effect = RuntimeError()
        with patch.object(vision.ctypes, "windll", mock), self.assertRaises(RuntimeError):
            vision._capture_client_rgb_ctypes_gdi(1, 1280, 720)
        mock.gdi32.DeleteDC.assert_called_once_with(13)
        mock.gdi32.DeleteObject.assert_not_called()
        mock.user32.ReleaseDC.assert_called_once()
        mock.user32.PrintWindow.assert_not_called()

    def test_non_finite_calibration_is_not_written(self):
        from backend import majsoul_adapter as adapter
        path = self.root / "coords.json"
        path.write_text("{}")
        with self.assertRaises(ValueError):
            adapter.save_coord_offsets({"global":{"offset_x":float("inf")}}, path)
        self.assertEqual(path.read_text(), "{}")

    def test_ocr_timeout_does_not_spawn_duplicate_worker(self):
        from backend import screen_vision as vision
        import subprocess
        reader = object.__new__(vision._PersistentWinRtOcrWorker)
        reader._lock = threading.RLock()
        reader._tmp_ps1_path = self.root / "test.ps1"
        reader._restart_after = 0
        reader._disabled = False
        child = reader._proc = Mock()
        child.poll.return_value = None
        child.wait.side_effect = subprocess.TimeoutExpired("test", 1)
        reader.close()
        self.assertIs(reader._proc, child)
        child.stdout.close.assert_not_called()
        with patch("subprocess.Popen") as launch:
            self.assertFalse(reader._ensure_started())
            launch.assert_not_called()
        child.poll.return_value = 0
        child.wait.side_effect = None
        reader.close()
        self.assertIsNone(reader._proc)
        child.stdout.close.assert_called_once()

    def test_ocr_eof_applies_cooldown(self):
        from backend import screen_vision as vision
        reader = object.__new__(vision._PersistentWinRtOcrWorker)
        reader._lock = threading.RLock()
        reader._tmp_ps1_path = self.root / "test.ps1"
        reader._restart_after = reader._seq = 0
        reader._disabled = False
        child = reader._proc = Mock()
        child.poll.return_value = None
        child.stdout.readline.return_value = ""
        with patch.object(vision, "_write_bmp_rgb"), patch("tempfile.gettempdir", return_value=str(self.root)), \
             patch("subprocess.Popen") as launch:
            image = vision.np.zeros((20, 20, 3), dtype=vision.np.uint8)
            self.assertEqual(reader.recognize(image, native=True), [])
            self.assertIsNone(reader._proc)
            self.assertFalse(reader._ensure_started())
            launch.assert_not_called()


class Routes(unittest.IsolatedAsyncioTestCase):
    async def test_mounted_monitor_config_over_asgi(self):
        path = "/api/monitor/config"
        scope = dict(type="http", asgi={"version":"3.0", "spec_version":"2.4"},
                     http_version="1.1", method="GET", scheme="http", path=path,
                     raw_path=path.encode(), root_path="", query_string=b"",
                     headers=[(b"host", b"localhost")], client=("127.0.0.1", 1), server=("localhost", 80))
        messages = []
        first = True
        async def receive():
            nonlocal first
            if first:
                first = False
                return {"type":"http.request", "body":b"", "more_body":False}
            await asyncio.Event().wait()
        async def send(message):
            messages.append(message)
        await asyncio.wait_for(app(scope, receive, send), 4)
        self.assertEqual(messages[0]["status"], 200)
        result = json.loads(b"".join(m.get("body", b"") for m in messages))
        self.assertEqual(result["execution_mode"], "simulation")

    async def test_takeover_runs_all_stop_steps(self):
        auto, mon, control = Mock(), Mock(), Mock()
        auto.stop.side_effect = OSError()
        control.revoke.side_effect = RuntimeError()
        with patch.object(rt, "control", control), patch.object(rt, "monitor", mon), \
             patch.object(rt, "autopilot", auto), patch.object(rt, "snapshot", return_value={}), \
             patch.object(rt.event_bus, "broadcast", new=AsyncMock()):
            with self.assertRaises(server.HTTPException) as error:
                await route("/api/control/takeover")()
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(error.exception.detail["failed"], ["revoke", "stop"])
        mon.set_execution_mode.assert_called_once()
        mon.abort_auto_next.assert_called_once()

    async def test_guard_cancels_inputs_and_requires_separate_confirmation(self):
        from backend import majsoul_adapter as adapter
        from control.execution_guard.guard import ExecutionGuard
        mon = rt.monitor
        guard = ExecutionGuard()
        summary = {}
        timer = Mock()
        auto = server.AutoPilotController()
        auto.config.enabled = True
        with (patch.object(rt.router, "execution_guard", guard),
              patch.object(rt, "autopilot", auto),
              patch.object(rt, "control", Mock()),
              patch.object(rt, "_event_loop", None),
              patch.object(rt, "snapshot", return_value={}),
              patch.object(rt.event_bus, "broadcast", new=AsyncMock()),
              patch.object(mon, "_redo_timer", timer),
              patch.object(mon, "_exec_queue", [{"summary": summary}]),
              patch.object(mon, "_auto_next_state", dict(active=True)),
              patch.object(mon, "_auto_next_cancel", threading.Event()),
              patch.object(mon, "_get_interaction_bridge") as bridge,
              patch.object(adapter.action_mod, "click_list", [(1, 2)]),
              patch.object(mon.config, "execution_mode", "real"),
              patch.object(mon.config, "auto_next_enabled", True)):
            before = mon._action_epoch
            await route("/api/guard/stop")()
            self.assertTrue(guard.is_stopped)
            self.assertEqual(mon.config.execution_mode, "simulation")
            self.assertFalse(mon.config.auto_next_enabled)
            self.assertTrue(mon._auto_next_cancel.is_set())
            self.assertFalse(mon._auto_next_state["active"])
            self.assertEqual(summary["status"], "cancelled")
            self.assertGreater(mon._action_epoch, before)
            self.assertFalse(mon._exec_queue)
            self.assertFalse(adapter.action_mod.click_list)
            timer.cancel.assert_called_once()
            self.assertFalse(auto.config.enabled)
            self.assertEqual(auto.status, "paused_guard")
            with patch.object(auto.config, "enabled", True):
                with self.assertRaises(server.HTTPException) as error:
                    await route("/api/guard/clear")({"confirm": True})
                self.assertEqual(error.exception.status_code, 409)
                self.assertTrue(guard.is_stopped)
            for endpoint, payload in (("/api/guard/clear", {}), ("/api/guard/clear", {"confirm": "true"}),
                                      ("/api/monitor/recover", {}), ("/api/monitor/auto-next/start", {}),
                                      ("/api/monitor/auto-next/config", {"enabled": True}),
                                      ("/api/monitor/config", monitor.MonitorConfigPatchReq(execution_mode="real"))):
                with self.assertRaises(server.HTTPException) as error:
                    await route(endpoint)(payload)
                self.assertEqual(error.exception.status_code, 409)
            self.assertTrue(guard.is_stopped)
            with patch.object(mon.config, "execution_mode", "real"):
                self.assertFalse(mon.input_allowed())
                self.assertFalse(mon._auto_next_click(0, 0, "cancel_match"))
                self.assertFalse(mon._is_epoch_active(None))
                with self.assertRaises(RuntimeError):
                    rt.real_executor.send_action({})
            bridge.assert_not_called()
            await route("/api/guard/clear")({"confirm": True})
            self.assertFalse(guard.is_stopped)
            self.assertFalse(mon.input_allowed())
            self.assertFalse(mon._is_epoch_active(before))

    async def test_recovery_never_resets_guard(self):
        router, mon = Mock(), Mock()
        router.execution_guard.is_stopped = True
        with patch.object(rt, "router", router), patch.object(rt, "monitor", mon):
            with self.assertRaises(server.HTTPException) as error:
                await route("/api/monitor/recover")({"clear_guard": True})
        self.assertEqual(error.exception.status_code, 409)
        mon.recover_from_afk_or_error.assert_not_called()
        router.execution_guard.clear_emergency_stop.assert_not_called()

    async def test_control_conflict_blocks_mode_change(self):
        router, mon, control = Mock(), Mock(), Mock()
        router.execution_guard.is_stopped = False
        control.revoke.side_effect = RuntimeError()
        with patch.object(rt, "router", router), patch.object(rt, "monitor", mon), patch.object(rt, "control", control):
            with self.assertRaises(server.HTTPException):
                await route("/api/monitor/execution-mode")(Mock(execution_mode="real"))
        mon.set_execution_mode.assert_not_called()

    async def test_toggle_rejects_ambiguous_input_and_stops_local_controller(self):
        auto = server.AutoPilotController()
        auto.config.enabled = True
        mon = Mock()
        mon.state_engine.total_events_processed = 0
        mon.get_config.return_value = dict(execution_mode="simulation")
        mon.set_execution_mode.return_value = {}
        with patch.object(rt, "autopilot", auto), patch.object(rt, "monitor", mon):
            toggle = route("/api/monitor/autopilot-toggle")
            for bad in ("false", "true", None, 1):
                with self.assertRaises(server.HTTPException) as error:
                    await toggle({"enabled": bad})
                self.assertEqual(error.exception.status_code, 422)
            mon.set_execution_mode.assert_not_called()
            result = await toggle({"enabled": False})
            self.assertFalse(result["enabled"])
            self.assertFalse(auto.config.enabled)
            mon.abort_auto_next.assert_called_once()
            mon.decide_now.assert_not_called()

    async def test_live_lobby_never_drives_simulator(self):
        router, mon, auto = Mock(), Mock(), Mock()
        router.execution_guard.is_stopped = False
        mon.get_config.return_value = dict(execution_mode="simulation")
        mon.state_engine.total_events_processed = 0
        mon.state_engine.kyoku_active = False
        mon.set_execution_mode.return_value = {}
        auto.config.enabled = False
        with patch.object(rt, "router", router), patch.object(rt, "monitor", mon), patch.object(rt, "autopilot", auto), patch.object(rt, "execution_backend", "majsoul"), patch.object(rt, "live_relay", None), patch.object(rt, "snapshot", return_value={}):
            for _ in range(3):
                await route("/api/monitor/autopilot-toggle")({"enabled": True})
            auto.start.assert_not_called()
            mon.decide_now.assert_not_called()
            mon.abort_auto_next.assert_not_called()

    async def test_failed_local_start_rolls_back(self):
        router, mon, auto = Mock(), Mock(), Mock()
        router.execution_guard.is_stopped = False
        mon.get_config.return_value = dict(execution_mode="simulation")
        mon.state_engine.total_events_processed = 0
        auto.config.enabled = False
        auto.start.side_effect = RuntimeError()
        with patch.object(rt, "router", router), patch.object(rt, "monitor", mon), \
             patch.object(rt, "autopilot", auto), patch.object(rt, "apply_script"):
            with self.assertRaises(server.HTTPException) as error:
                await route("/api/monitor/autopilot-toggle")({"enabled": True})
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual([c.args[0] for c in mon.set_execution_mode.call_args_list], ["real", "simulation"])
        mon.decide_now.assert_not_called()

    async def test_strategy_sync_failure_restores_router(self):
        router = Mock(active_preset="before", active_model_code="M07", use_meta_controller=True, manual_weights=1)
        def update(name):
            router.active_preset = name
            router.active_model_code = "M01"
            router.use_meta_controller = False
            router.manual_weights = None
        router.set_preset.side_effect = update
        with patch.object(rt, "router", router), patch.object(rt, "capture_strategy_before"), \
             patch.object(rt.monitor, "update_config", side_effect=ValueError()):
            with self.assertRaises(server.HTTPException):
                await route("/api/strategy/preset")(Mock(preset="mortal_raw"))
        self.assertEqual((router.active_preset, router.active_model_code, router.use_meta_controller, router.manual_weights),
                         ("before", "M07", True, 1))

    async def test_floating_stop_retains_failed_process(self):
        import inspect
        stop = route("/api/floating-hud/stop")
        state = inspect.getclosurevars(stop).nonlocals["_floating_hud_proc"]
        child = Mock()
        child.poll.return_value = None
        child.terminate.side_effect = OSError()
        child.kill.side_effect = OSError()
        with patch.dict(state, proc=child, pid=123):
            with self.assertRaises(server.HTTPException):
                await stop()
            self.assertIs(state["proc"], child)
            child.kill.side_effect = None
            self.assertTrue((await stop())["stopped"])
            self.assertIsNone(state["proc"])
            child.wait.assert_called_once()

    async def test_health_survives_model_probe_error(self):
        router = Mock()
        router.models = {"mortal": Mock()}
        router.models["mortal"].status.side_effect = TimeoutError()
        with patch.object(rt, "router", router):
            failed = await route("/api/health")()
            self.assertFalse(failed["mortal_konten_online"])
            self.assertTrue(failed["model_status_error"])
            router.models["mortal"].status.side_effect = None
            router.models["mortal"].status.return_value.available = True
            router.neural_status.return_value = {}
            restored = await route("/api/health")()
        self.assertFalse(restored["model_status_error"])
        self.assertTrue(restored["fault_history"]["server.model_status"]["recovery_observed"])

    async def test_config_failure_not_reported_as_success(self):
        mon = Mock(_config_error="write_failed")
        with patch.object(rt, "monitor", mon), self.assertRaises(server.HTTPException) as error:
            await route("/api/monitor/config")(Mock())
        self.assertEqual(error.exception.status_code, 503)

    async def test_explicit_stop_is_preserved(self):
        router, mon = Mock(), Mock()
        router.execution_guard.is_stopped = True
        mon.get_config.return_value = dict(execution_mode="simulation")
        with patch.object(rt, "router", router), patch.object(rt, "monitor", mon), self.assertRaises(server.HTTPException):
            await route("/api/monitor/autopilot-toggle")({"enabled": True})
        router.execution_guard.clear_emergency_stop.assert_not_called()
        mon.set_execution_mode.assert_not_called()

    async def test_server_start_rollback(self):
        router, mon, auto, control = Mock(), Mock(), Mock(), Mock()
        router.execution_guard.is_stopped = control.active.return_value = False
        auto.config.enabled = True
        auto.stop.side_effect = RuntimeError()
        mon.config.execution_mode = "simulation"
        with patch.object(rt, "router", router), patch.object(rt, "monitor", mon), \
             patch.object(rt, "autopilot", auto), patch.object(rt, "control", control), \
             patch.object(rt, "execution_backend", "majsoul"), patch.object(rt, "apply_script"), \
             patch.object(rt, "_save_user_prefs", return_value=True), self.assertRaises(server.HTTPException):
            await route("/api/autopilot/start")()
        self.assertEqual([c.args[0] for c in mon.set_execution_mode.call_args_list], ["real", "simulation"])

    async def test_broadcast_retry_uses_fresh_snapshot(self):
        with patch.object(rt, "snapshot", side_effect=[{"v":1}, {"v":2}]), \
             patch.object(rt.event_bus, "broadcast", new=AsyncMock(side_effect=[OSError(), None])) as send:
            with self.assertRaises(OSError):
                await rt._push_fn("window_changed")
            self.assertTrue(rt._hud_retry.is_set())
            await rt._push_fn("state")
            self.assertFalse(rt._hud_retry.is_set())
            self.assertEqual(send.call_args.args, ("state", {"event":"state", "v":2}))

    async def test_health_exposes_history_without_error_text(self):
        health.faults.record("test.health", RuntimeError("sensitive detail"))
        result = await route("/api/health")()
        self.assertEqual(result["fault_history"]["test.health"]["error"], "RuntimeError")
        self.assertNotIn("sensitive detail", str(result["fault_history"]))


class StartupRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_window_retry_and_independent_cleanup(self):
        from backend.control_panel import dependencies
        observed = threading.Event()
        calls = []
        def discover():
            calls.append(1)
            if len(calls) == 1:
                raise OSError()
            observed.set()
            return {"hwnd": 0, "pid": 0}
        delivered = asyncio.Event()
        async def broadcast(event, data):
            if event == "state" and data.get("fresh") is True:
                delivered.set()
        rt._hud_retry.set()
        with patch.object(rt, "watcher_failed", True), \
             patch.object(rt.monitor, "start_game_watcher", side_effect=[OSError(), None]) as restart, \
             patch.object(rt, "snapshot", return_value={"fresh": True}), \
             patch.object(rt.event_bus, "broadcast", side_effect=broadcast), \
             patch.object(server, "get_game_window_info", side_effect=discover), \
             patch.object(rt.monitor, "stop_game_watcher", side_effect=OSError()), \
             patch.object(rt.monitor.mortal_client, "shutdown") as close, \
             patch.object(dependencies, "close") as stop:
            async with app.router.lifespan_context(app):
                self.assertTrue(await asyncio.to_thread(observed.wait, 4))
                await asyncio.wait_for(delivered.wait(), timeout=3)
                self.assertFalse(rt._hud_retry.is_set())
                for _ in range(40):
                    if health.faults.snapshot()["server.window_refresh"]["recovery_observed"]:
                        break
                    await asyncio.sleep(.01)
                self.assertTrue(health.faults.snapshot()["server.window_refresh"]["recovery_observed"])
                for _ in range(70):
                    if not rt.watcher_failed:
                        break
                    await asyncio.sleep(.05)
                self.assertFalse(rt.watcher_failed)
                self.assertEqual(restart.call_count, 2)
            self.assertTrue(app.state.window_task.done() and app.state.resource_task.done())
            close.assert_called_once()
            stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()

