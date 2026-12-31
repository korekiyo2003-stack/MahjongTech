"""Isolated Mortal startup tests. No network, model files or real subprocesses."""
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_model_selection as fixture
from backend import live_engine_router as engines


class ColdStart(unittest.TestCase):
    def setUp(self):
        fixture.Selection.setUp(self)
        self.addCleanup(self.router.shutdown)
        self.local = dict(id="mortal-test", family="mortal", players=4, installed=True,
                          runnable=True, purposes=["live"], runtime={"kind": "onnx-study"})
        self.cards[self.local["id"]] = self.local

    def warm(self):
        self.assertTrue(self.router.prewarm_async(4))
        self.router._warm_thread.join(3)
        self.assertFalse(self.router._warm_thread.is_alive())

    def test_offline_preloads_and_reuses_without_fake_inference(self):
        self.router.set_live_model(fixture.MORTAL)
        http = self.router._http_client
        http.health.return_value = Mock(ok=False, error="WinError 10061")
        with patch.object(engines, "_WarmMortalLocalWorker") as factory:
            worker = factory.return_value
            worker.evaluate.return_value = dict(engine="local")
            self.warm()
            self.warm()
            worker.evaluate.assert_not_called()
            self.assertEqual(self.router.live_snapshot()["performance"]["calls"], 0)
            self.router.evaluate(seat=0, events=[])
            http.evaluate.assert_not_called()
            factory.assert_called_once_with("mortal-test")
            worker.evaluate.assert_called_once()
            self.router._sidecar_offline_until = 0.0
            http.evaluate.return_value = Mock(engine="Mortal", raw={})
            self.router.evaluate(seat=0, events=[])
            http.evaluate.assert_called_once()

    def test_live_http_skips_worker(self):
        self.router.set_live_model(fixture.MORTAL)
        self.router._http_client.health.return_value = Mock(ok=True)
        with patch.object(engines, "_WarmMortalLocalWorker") as factory:
            self.warm()
            factory.assert_not_called()

    def test_stale_warmup_released(self):
        self.router.set_live_model("mortal-test")
        busy, release = threading.Event(), threading.Event()
        worker = Mock()
        def slow(mid):
            busy.set()
            release.wait(4)
            return worker
        with patch.object(engines, "_WarmMortalLocalWorker", side_effect=slow):
            self.assertTrue(self.router.prewarm_async())
            try:
                self.assertTrue(busy.wait(2))
                self.assertFalse(self.router.prewarm_async())
                self.router.set_live_model(fixture.EPS)
            finally:
                release.set()
            self.router._warm_thread.join(2)
            worker.close.assert_called_once()
            self.assertFalse(self.router._mortal_workers)

    def test_no_hidden_reconnect_on_refusal_or_timeout(self):
        client = engines.MortalClient(engines.MortalClientConfig(max_retries=0))
        self.addCleanup(client.close)
        for error in (ConnectionRefusedError, TimeoutError):
            with patch.object(client._fast_client, "_connect", side_effect=error) as connect, \
                 patch.object(client._session, "post") as post:
                with self.assertRaises(error):
                    client._post_evaluate("/evaluate", {}, 5.0)
                connect.assert_called_once()
                post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
