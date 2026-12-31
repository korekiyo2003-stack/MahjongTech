"""No real processes, listeners or user files are needed for these tests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "consumer-runtime"))
from backend.managed_services import ManagedServices, ServiceError, settings
from backend.service_commands import monitor_command, mortal_command


class Launch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.local = self.home / "services.local.json"
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.pair = ManagedServices(self.home, {"mortal_url":"http://127.0.0.1:17000", "monitor_port":17001}, {})

    def test_old_config_and_overrides(self):
        from backend.hud_config import load
        file = self.home / "old.yaml"
        raw = "service: {port: 22000, mortal_url: 'http://localhost:22001'}"
        file.write_text(raw)
        os.environ["RIICHI_CONFIG"] = str(file)
        self.assertEqual(load()["service"]["mortal_port"], 22001)
        os.environ["RIICHI_MORTAL_PORT"] = "22002"
        self.assertEqual(load()["service"]["mortal_url"], "http://127.0.0.1:22002")
        os.environ.update(MORTAL_URL="http://localhost:22003/", RIICHI_MORTAL_TIMEOUT_SEC="0.8")
        service = load()["service"]
        self.assertEqual((service["mortal_port"], service["mortal_timeout_sec"]), (22003, 0.8))
        for key, value in (("RIICHI_PORT", "0"), ("RIICHI_MONITOR_PORT", "22003"),
                           ("RIICHI_MORTAL_TIMEOUT_SEC", "nan"), ("MORTAL_URL", "file:///bad")):
            with patch.dict(os.environ, {key:value}), self.assertRaises(ValueError):
                load()
        self.assertEqual(file.read_text(), raw)

    def test_block_partial_launch(self):
        with patch.object(self.pair, "_status", side_effect=["stopped", "error"]),              patch.object(self.pair, "_plan"), patch("subprocess.Popen") as launch:
            with self.assertRaises(ServiceError):
                self.pair.start("research")
            launch.assert_not_called()

    def test_refresh_while_owned(self):
        from unittest.mock import Mock
        self.pair.model_url = lambda: "http://localhost:22100"
        with patch.object(self.pair, "_plan"):
            self.pair.preflight(offline=True)
        self.assertEqual(self.pair.endpoints["mortal"], "http://localhost:22100/health")
        self.pair.children["research"] = Mock()
        self.pair.children["research"].poll.return_value = None
        self.pair.model_url = lambda: "http://localhost:22101"
        with self.assertRaises(ServiceError):
            self.pair.preflight(offline=True)
        self.assertEqual(self.pair.url, "http://localhost:22100")

    def test_command_contract(self):
        core = self.home / "测试目录 O'Brien"
        args = monitor_command(core, "python", 17001, self.pair.url)
        self.assertIn(str(core / "service.py"), args)
        self.assertIn("--local-research", args)
        for key, value in (("--executor", "simulator"), ("--monitor-port","17001"),
                           ("--mortal-url",self.pair.url), ("--monitor-host","127.0.0.1")):
            self.assertEqual(args[args.index(key)+1], value)
        for supervised in (True, False):
            entry = mortal_command(core, "test-distro", 17000, supervised=supervised)
            self.assertIn(str(core), entry)
            self.assertEqual(entry[-1], "17000")

    def test_environment_precedence(self):
        self.local.write_text(json.dumps({"research_core":"private", "distro":"other"}))
        os.environ["RIICHI_ENGINE"] = "alternate"
        engine, core, python, distro, _ = settings(self.home, {"engine":"first", "distro":"first"})
        self.assertEqual(engine, self.home / "alternate")
        self.assertEqual(core, self.home / "private")
        self.assertTrue(python.is_relative_to(core))
        self.assertEqual(distro, "other")

    def test_invalid_config_is_visible(self):
        self.local.write_text("{")
        with self.assertRaises(ServiceError):
            settings(self.home, {})
        self.assertEqual(self.local.read_text(), "{")

    def test_no_start_on_unrelated_listener(self):
        with patch.object(self.pair, "_status", return_value="error"), patch("subprocess.Popen") as launch:
            with self.assertRaises(ServiceError):
                self.pair.start("mortal")
            launch.assert_not_called()

    def test_missing_monitor_preflight(self):
        with patch.object(self.pair, "_status", return_value="stopped"), patch("subprocess.Popen") as launch:
            with self.assertRaisesRegex(ServiceError, "service.py"):
                self.pair.start("research")
            launch.assert_not_called()

    def test_existing_services_need_no_local_install(self):
        with patch.object(self.pair, "_status", return_value="running"), patch("subprocess.Popen") as launch:
            self.pair.start("research")
            with self.assertRaises(ServiceError):
                self.pair.stop("mortal")
            launch.assert_not_called()

    def test_remote_url_not_replaced_by_local_worker(self):
        self.pair.url = "https://example.invalid/models"
        with self.assertRaises(ServiceError):
            self.pair._plan("mortal")


if __name__ == "__main__":
    unittest.main()
