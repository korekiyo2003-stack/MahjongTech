import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hud_doctor import link_status, valid_service, deployment_status, resolve_hud, HudUnavailable
import hashlib
import json
import tempfile


class Discovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / "logs").mkdir()
        self.log = self.home / "logs/chain.log"
        self.record = "ensure_hud_backend | 悬浮窗后端 :24002 (pid 80) 就绪，用时 200 ms\n"
        self.log.write_text(self.record, encoding="utf-8")
        env = patch.dict(os.environ, {"RIICHI_PROFILE": "default"})
        env.start()
        os.environ.pop("RIICHI_PORT", None)
        self.addCleanup(env.stop)
        probe = patch("hud_doctor.read_json")
        self.probe = probe.start()
        self.addCleanup(probe.stop)
        self.health = dict(service="riichi-consumer-app", product="mahjongtech-consumer",
                           status="ok", profile="default", pid=80, port=24002)
        self.probe.return_value = self.health

    def test_newest_ready_record(self):
        self.log.write_text(self.record.replace("24002", "24003") + self.record
                            + "ensure_hud_backend | 启动自有悬浮窗后端 :24004", encoding="utf-8")
        self.assertEqual(resolve_hud(self.home, 24001)[2], "desktop")
        self.probe.assert_called_once_with("http://127.0.0.1:24002/api/health")

    def test_rotation(self):
        self.log.rename(self.log.with_name("chain.old.log"))
        self.assertEqual(resolve_hud(self.home, 24001)[2], "desktop")

    def test_stale_or_invalid(self):
        for bad in (dict(self.health, pid=91), dict(self.health, profile="test"),
                    dict(self.health, port=24003), [], TimeoutError()):
            with self.subTest(bad=bad):
                self.probe.side_effect = [bad, dict(self.health, port=24001)]
                self.assertEqual(resolve_hud(self.home, 24001)[2], "config")

    def test_fallback_readiness_and_restart(self):
        import hud_doctor
        sys.path.insert(0, str(hud_doctor.ROOT / "consumer-runtime"))
        self.addCleanup(sys.path.pop, 0)
        from backend.hud_config import load
        svc = load()["service"]
        ver = hud_doctor.source_versions()
        health = dict(self.health, relay_port=svc["proxy_port"], hud_assets_ok=True,
                      model_port=svc["mortal_port"], monitor_port=svc["monitor_port"],
                      version=ver["version"], contract_version=ver["contract"])
        state = dict(contract_version=ver["contract"], hud_link=dict(state="no_window"), monitor=dict(execution_mode="simulation"),
                     live_model=dict(id="model", backend="local", model_state="responded", last_engine="v760", available_models=[dict(id="model", runnable=True)]),
                     majsoul_bridge=dict(game_window_detected=False, proxy_alive=True, relay_connected=True))
        quota = dict(auto_next=dict(enabled=False, max_games=0))
        with patch("hud_doctor.deployment_status", return_value=([], True)), \
             patch("backend.service_health.hud_assets_ready", return_value=True), \
             patch("backend.service_health.StatusCache") as cache:
            cache.return_value.get.return_value = {"services": [
                dict(name=name, port=port, status="running")
                for name, port in (("mortal", 24004), ("relay", 24005))]}
            for pid in (80, 81):
                self.probe.side_effect = [health, state, quota, dict(health, pid=pid)]
                result = hud_doctor.check(self.home)
                self.assertEqual(result["ok"], pid == 80)
                self.assertEqual(result["port_source"], "desktop")
                self.assertFalse(result["data_live"])
                if pid != 80:
                    self.assertEqual(result["failure"], "hud_changed")
            for key in ("preferences_write_failed", "preferences_read_failed", "watcher_failed",
                        "hud_push_pending", "model_status_error", "settings_error"):
                with self.subTest(key=key):
                    degraded = dict(health, **{key: True})
                    self.probe.side_effect = [degraded, state, quota, degraded]
                    self.assertFalse(hud_doctor.check(self.home)["ok"])

    def test_upgrade_and_model_readiness(self):
        from hud_doctor import compatibility, model_status, source_versions
        expected = source_versions()
        old = compatibility(expected, {}, {})
        self.assertFalse(old["version_matches"])
        self.assertFalse(old["contract_matches"])
        health = dict(version=expected["version"], contract_version=expected["contract"])
        self.assertFalse(compatibility(expected, health, dict(contract_version="other"))["contract_matches"])
        model = dict(id="mortal-local", available_models=[dict(id="mortal-local", runnable=True)])
        self.assertFalse(model_status(model, True)["model_ok"])
        model.update(backend="local", model_state="responded", last_engine="onnx")
        self.assertTrue(model_status(model, False)["model_ok"])
        model.update(backend="http")
        self.assertFalse(model_status(model, False)["model_ok"])
        self.assertTrue(model_status(model, True)["model_ok"])
        self.assertFalse(model_status(dict(model, fallback="rules"), True)["model_ok"])

    def test_preflight_without_processes_or_network(self):
        import hud_doctor
        with patch.dict(os.environ, {}, clear=True), patch("subprocess.Popen") as launch:
            sys.path.insert(0, str(hud_doctor.ROOT / "consumer-runtime"))
            self.addCleanup(sys.path.pop, 0)
            with patch("backend.managed_services.probe") as probe:
                self.assertFalse(hud_doctor.preflight(self.home)["ok"])
                for name in ("mortal_engine/server.py", "mortal_engine/.wsl_venv/pyvenv.cfg",
                             "research/core/service.py", "research/core/mortal_integration/monitor_server.py",
                             "research/core/venv/Scripts/python.exe"):
                    file = self.home / "services" / name
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.touch()
                result = hud_doctor.preflight(self.home)
                self.assertTrue(result["ok"], result)
                probe.assert_not_called()
                self.probe.assert_not_called()
                launch.assert_not_called()

    def test_explicit_port_is_strict(self):
        with self.assertRaises(HudUnavailable):
            resolve_hud(self.home, 24001, 24003)
        self.probe.assert_called_once_with("http://127.0.0.1:24003/api/health")

    def test_env_is_strict(self):
        with patch.dict(os.environ, {"RIICHI_PORT": "24001"}):
            with self.assertRaises(HudUnavailable):
                resolve_hud(self.home, 24001)
        self.probe.assert_called_once_with("http://127.0.0.1:24001/api/health")

    def test_invalid_port(self):
        with self.assertRaises(HudUnavailable):
            resolve_hud(self.home, 24001, 0)
        self.probe.assert_not_called()

    def test_restart_on_same_port(self):
        self.probe.return_value = dict(self.health, pid=81)
        self.assertEqual(resolve_hud(self.home, 24002)[2], "config")
        self.probe.assert_called_once()


class Doctor(unittest.TestCase):
    def setUp(self):
        self.bridge = dict(game_window_detected=False, proxy_alive=True, relay_connected=True)

    def test_standby(self):
        self.assertEqual(link_status("no_window", self.bridge, True),
                         dict(link_ok=True, standby=True, data_live=False))

    def test_lost_relay(self):
        self.assertFalse(link_status("no_window", self.bridge, False)["link_ok"])
        self.bridge["proxy_alive"] = False
        self.assertFalse(link_status("no_window", self.bridge, True)["link_ok"])

    def test_standby_requires_heartbeat(self):
        self.bridge["relay_connected"] = False
        self.assertFalse(link_status("no_window", self.bridge, True)["link_ok"])

    def test_deployment(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            package = Path(tmp) / "app" / "consumer-runtime"
            source.mkdir()
            package.mkdir(parents=True)
            name = Path("file.py")
            for folder in (source, package):
                (folder / name).write_bytes(b"good")
            manifest = package.parent / "hud-files.json"
            self.assertEqual(deployment_status(source, package, [name]), ([], False))
            manifest.write_text(json.dumps({"consumer-runtime/file.py": hashlib.sha256(b"good").hexdigest()}))
            self.assertEqual(deployment_status(source, package, [name]), ([], True))
            (package / name).write_bytes(b"old")
            self.assertEqual(deployment_status(source, package, [name]), (["file.py"], False))
            manifest.write_text("{")
            self.assertFalse(deployment_status(source, package, [name])[1])

    def test_stale_state(self):
        self.assertFalse(link_status("live", self.bridge, True)["data_live"])
        self.bridge["game_window_detected"] = True
        self.assertFalse(link_status("no_window", self.bridge, True)["link_ok"])
        self.assertFalse(link_status("waiting", self.bridge, True)["link_ok"])
        self.assertTrue(link_status("live", self.bridge, True)["data_live"])
        self.bridge["relay_connected"] = False
        self.assertFalse(link_status("live", self.bridge, True)["data_live"])

    @patch.dict(os.environ, {"RIICHI_PROFILE": "default"})
    def test_wrong_endpoint(self):
        health = dict(service="riichi-consumer-app", product="mahjongtech-consumer",
                      profile="default", pid=42, port=24001, status="ok")
        self.assertTrue(valid_service(health, 24001))
        for change in (dict(profile="test"), dict(pid=0), dict(port=24002), dict(product="other")):
            self.assertFalse(valid_service({**health, **change}, 24001))


if __name__ == "__main__":
    unittest.main()
