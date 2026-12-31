"""Isolated status and settings regression tests."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "consumer-runtime"))
from backend import service_health as health
from backend.hud_prefs import HudPreferencesStore


class Resources(unittest.TestCase):
    def test_long_run_and_stale_report(self):
        from types import SimpleNamespace
        proc = SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=i * 1000000),
                               num_threads=lambda: 6, num_handles=lambda: 120 + i,
                               cpu_times=lambda: SimpleNamespace(user=i * 3, system=0))
        monitor = health.ResourceMonitor(lambda: proc)
        self.assertEqual(monitor.snapshot()["status"], "pending")
        with patch.object(health.time, "monotonic", lambda: i * 30):
            for i in range(7 * 24 * 120):
                monitor.sample()
            snap = monitor.snapshot()
            self.assertEqual((snap["samples"], snap["window_s"]), (121, 3600))
            self.assertEqual(snap["delta"], dict(rss_mb=120, threads=0, handles=120))
            self.assertEqual(snap["cpu_percent"], 10)
            snap["current"]["threads"] = 100
            self.assertEqual(monitor.snapshot()["current"]["threads"], 6)
            i += 3
            self.assertEqual(monitor.snapshot()["status"], "stale")
            i += 121
            monitor.sample()
            self.assertEqual(monitor.snapshot()["samples"], 1)

    def test_sustained_growth_not_spikes(self):
        from types import SimpleNamespace
        proc = SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=(200 + growth) * 1000000),
                               num_threads=lambda: 6 + growth, num_handles=lambda: 100 + growth,
                               cpu_times=lambda: SimpleNamespace(user=0, system=0))
        monitor = health.ResourceMonitor(lambda: proc)
        with patch.object(health.time, "monotonic", lambda: i * 30), self.assertLogs(health.__name__) as log:
            for i, growth in enumerate((0, 300, 0, 300, 300, 300, 300, 0)):
                monitor.sample()
                alerts = monitor.snapshot()["alerts"]
                self.assertEqual(set(alerts), {"rss_mb", "threads", "handles"} if i in (5, 6) else set())
        self.assertEqual(len(log.output), 1)

    def test_failure_and_recovery(self):
        import psutil
        self.assertEqual(health.ResourceMonitor(None).snapshot()["status"], "disabled")
        monitor = health.ResourceMonitor(psutil.Process)
        with patch.object(monitor, "factory", side_effect=OSError("private")):
            monitor.sample()
        self.assertEqual(monitor.snapshot()["error"], "OSError")
        monitor.sample()
        report = monitor.snapshot()
        self.assertEqual((report["status"], report["failures"]), ("ok", 1))
        self.assertGreater(report["current"]["rss_mb"], 0)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(self.server.code)
        self.end_headers()
        self.wfile.write(json.dumps(self.server.data).encode())

    def log_message(self, *args):
        pass


class Health(unittest.TestCase):
    def endpoint(self, data):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.data = data
        server.code = 200
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
        return server

    def setUp(self):
        self.mortal = self.endpoint(dict(status="ok", engine="mortal-v3"))
        self.research = self.endpoint(dict(service_running=True, mortal={}))
        self.relay = self.endpoint(dict(service="mahjongtech-relay", ok=True))
        self.cache = health.StatusCache(f"http://127.0.0.1:{self.mortal.server_port}",
                                        self.research.server_port, lambda: self.relay.server_port)

    def test_model_health_rejects_inconsistent_replies(self):
        url = f"http://127.0.0.1:{self.mortal.server_port}/health"
        for change in (dict(ok=False), dict(ready=False), dict(model_loaded=False),
                       dict(error="failed"), dict(port=1)):
            self.mortal.data = dict(status="ok", engine="mortal", **change)
            self.assertNotEqual(health.probe("mortal", url)["status"], "running", change)
        self.mortal.data = dict(status="ok", engine="mortal")
        self.assertEqual(health.probe("mortal", url)["status"], "running")

    def test_port_changed(self):
        self.assertEqual(self.cache.get()["overall"], "healthy")
        self.relay = self.endpoint(dict(ok=True, service="other"))
        report = self.cache.get()
        self.assertEqual(report["overall"], "degraded")
        self.assertEqual(report["services"][2]["port"], self.relay.server_port)
        self.assertNotIn("mode", report["services"][2])

    def test_model_change_invalidates_status(self):
        self.cache.mortal_url = lambda: f"http://127.0.0.1:{self.mortal.server_port}"
        self.assertEqual(self.cache.get()["overall"], "healthy")
        self.mortal = self.endpoint(dict(service="other"))
        report = self.cache.get()
        self.assertEqual(report["services"][0]["port"], self.mortal.server_port)
        self.assertEqual(report["overall"], "degraded")

    def test_bad_http_and_recovery(self):
        self.mortal.code = 503
        self.assertEqual(self.cache.get()["services"][0]["status"], "error")
        self.mortal.code = 200
        self.assertEqual(self.cache.get(force=True)["overall"], "healthy")
        self.research.data = {"service_running": "false", "mortal": {}}
        self.assertEqual(self.cache.get(force=True)["overall"], "degraded")

    def test_misidentified(self):
        self.mortal.data = dict(status="ok", engine="other")
        self.relay.data["port"] = 1
        self.assertEqual([s["status"] for s in self.cache.get()["services"]], ["error","running","error"])

    def test_timeout_is_not_stopped(self):
        with patch("http.client.HTTPConnection.request", side_effect=TimeoutError):
            row = health.probe("relay", "http://127.0.0.1/api/health")
        self.assertEqual(row["status"], "error")
        self.assertIn("超时", row["message"])

    def test_closed(self):
        self.relay.shutdown()
        self.relay.server_close()
        self.assertEqual(self.cache.get()["services"][2]["status"], "stopped")


class Assets(unittest.TestCase):
    def test_missing_and_modified(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            (root / "index.html").write_text('<script src="/hud/assets/a.js"></script><link href="/hud/assets/a.css">')
            (root / "assets/a.js").write_text("console.log(1)")
            self.assertFalse(health.hud_assets_ready(root))
            (root / "assets/a.css").write_text("body {}")
            manifest = {"consumer-runtime/dist-hud/" + name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                        for name in ("index.html", "assets/a.js", "assets/a.css")}
            (root / "hud-build.json").write_text(json.dumps(manifest))
            self.assertTrue(health.hud_assets_ready(root))
            (root / "assets/a.js").write_text("console.log(2)")
            self.assertFalse(health.hud_assets_ready(root))


class Preferences(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / "prefs.json"
        self.store = HudPreferencesStore(self.file)
        self.store.update({"hud_style": "ink"})

    def test_failed_replace(self):
        original = self.file.read_bytes()
        with patch("backend.hud_prefs.os.replace", side_effect=PermissionError("blocked")):
            with self.assertRaises(PermissionError):
                self.store.update({"hud_style": "minimal"})
        self.assertEqual(self.store.get()["hud_style"], "ink")
        self.assertEqual(original, self.file.read_bytes())
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])

    def test_corrupt_file(self):
        self.file.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.update({"hud_style": "cyber"})
        self.assertEqual(self.file.read_text(), "{")

    def test_preserve_external_edits(self):
        other = HudPreferencesStore(self.file)
        other.update({"hud_style": "minimal"})
        self.store.update({"watch": {"show_controls": False}})
        self.assertEqual(HudPreferencesStore(self.file).get()["hud_style"], "minimal")


if __name__ == "__main__":
    unittest.main()
