"""Isolated Windows launcher regression tests. Only touch a private sleeping child."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "consumer-runtime/scripts"))
import deploy_consumer_env as launcher


class Launcher(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows process handle test")
    def test_recycled_or_unverified_pid_is_not_stopped(self):
        exe = sys._base_executable
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(launcher, "DATA_HOME", Path(tmp)), \
                patch.object(launcher, "OWNED_PIDS_FILE", Path(tmp) / "owned_pids.json"):
            child = subprocess.Popen([exe, "-I", "-B", "-c", "import time; time.sleep(90)"])
            try:
                started = launcher._started_filetime(int(child._handle))
                owned = dict(role="hud_backend", pid=child.pid, exe=exe, created_filetime=started)
                for change in ({"created_filetime": started - 1}, {"exe": exe + ".old"},
                               {"role": "other"}, {"created_filetime": None}):
                    launcher._save_owned([{**owned, **change}])
                    self.assertEqual(launcher._stop_owned_only(), [])
                    self.assertIsNone(child.poll())
                launcher._save_owned([owned])
                self.assertEqual(launcher._stop_owned_only(), [child.pid])
                child.wait(timeout=5)
                self.assertEqual(launcher._load_owned(), [])
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=5)

    def test_existing_foreign_service_is_left_alone(self):
        fake = dict(service=launcher.EXPECTED_SERVICE, product="other", status="ok")
        with tempfile.TemporaryDirectory() as tmp, patch.object(launcher, "LOGS_DIR", Path(tmp)), \
                patch.object(launcher, "port_open", return_value=True), \
                patch.object(launcher, "http_get", return_value=fake), \
                patch.object(launcher, "discover_python") as discover:
            self.assertEqual(launcher.cmd_up(15683)["error"], "port_occupied_by_other")
            discover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
