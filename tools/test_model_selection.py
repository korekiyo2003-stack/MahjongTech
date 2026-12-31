"""Model selection tests using private files. No real registry, workers or HTTP."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / sub) for sub in ("consumer-runtime", "consumer-runtime/vendor", "relay")]
from backend import live_engine_router as engines

MORTAL = engines.DEFAULT_LIVE_MODEL_ID
EPS = "epsilon-prism-4p-v760"


class ModelHealth(unittest.TestCase):
    def test_switch_rejects_unloaded_model(self):
        owner = Mock(_mortal_url="http://localhost:20001", _timeout_sec=1)
        client = engines.LiveEngineRouter._build_http_client(owner)
        self.addCleanup(client.close)
        with patch.object(client._session, "get") as get:
            response = get.return_value
            response.status_code = 200
            for flags, ok in ((dict(model_loaded=False), False), (dict(port=20002), False),
                              (dict(ready=False), False), (dict(port=20001), True)):
                response.json.return_value = dict(status="ok", engine="Mortal-v3", **flags)
                self.assertEqual(client.health().ok, ok, flags)


class Selection(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.file = root / "active.json"
        self.file.write_text(json.dumps({"live": EPS, "review": MORTAL}))
        cards = {
            mid: dict(id=mid, name=mid, family=mid.split("-")[0], players=4, runnable=True,
                      installed=True, purposes=["live"], runtime={"kind": kind})
            for mid, kind in ((MORTAL, "http"), (EPS, "java"))
        }
        self.cards = cards
        reg = self.reg = Mock()
        reg.DEFAULT_ACTIVE = {"live": MORTAL}
        reg.PURPOSES = {"live": "实时"}
        reg.active.side_effect = lambda: json.loads(self.file.read_text())
        reg.find.side_effect = cards.__getitem__
        reg.model_dirs.side_effect = lambda: list(cards)
        reg.card.side_effect = cards.__getitem__
        reg.list_all.side_effect = lambda: dict(models=list(cards.values()), active=reg.active())
        def select(purpose, mid):
            data = dict(reg.active(), **{purpose: mid})
            self.file.write_text(json.dumps(data))
            return {"active": data}
        reg.select.side_effect = select
        for p in (patch.object(engines, "_MODELS_ROOT", root),
                  patch.object(engines.LiveEngineRouter, "_registry_mod", return_value=reg),
                  patch.object(engines.LiveEngineRouter, "_is_standalone_consumer", return_value=False),
                  patch.object(engines.LiveEngineRouter, "_build_http_client", return_value=Mock())):
            p.start()
            self.addCleanup(p.stop)
        self.router = engines.LiveEngineRouter()

    def test_router_uses_configured_timeout_and_rejects_conflicts(self):
        with patch.dict(engines.SERVICE, mortal_timeout_sec=2.75):
            router = engines.LiveEngineRouter()
            self.assertEqual(router._timeout_sec, 2.75)
            before = router.revision
            for value in (False, 0, float("inf")):
                with self.assertRaises(ValueError):
                    router.update_http_config(timeout_sec=value)
            with self.assertRaises(ValueError):
                router.update_http_config(base_url=f"http://localhost:{engines.SERVICE['monitor_port']}")
            self.assertEqual(router.revision, before)
            self.assertEqual(router._timeout_sec, 2.75)

    def test_standalone_catalog_and_persisted_local_selection(self):
        self.file.write_text(json.dumps({"live": MORTAL, "review": "existing"}))
        with patch.object(self.router, "_registry_mod", side_effect=ImportError), \
                patch.object(self.router, "_is_standalone_consumer", return_value=True):
            self.assertIsNone(self.router.catalog_issue())
            self.assertTrue(self.router._uses_http(self.router.get_active_card()))
            model = self.file.parent / "downloaded"
            model.mkdir()
            metadata = dict(id=model.name, file="model.onnx", players=4, use="review",
                            sha256="a"*64, bytes=4)
            (model / "model.json").write_text(json.dumps(metadata))
            with self.assertRaises(ValueError):
                self.router.set_live_model(model.name)
            (model / "model.onnx").write_bytes(b"test")
            self.router.set_live_model(model.name)
            self.assertFalse(self.router._uses_http(self.router.get_active_card()))
            self.assertIsNone(self.router.catalog_issue())
            self.assertEqual(json.loads(self.file.read_text()), {"live": model.name, "review": "existing"})
            (model / "model.onnx").write_bytes(b"truncated")
            self.assertTrue(self.router.catalog_issue())
            self.router.set_live_model(MORTAL)
            self.assertEqual(self.router.active_model_id, MORTAL)

    def test_read_only_status(self):
        for _ in range(3):
            self.router.get_active_card()
            self.router.list_live_models()
            self.router.catalog_issue()
        self.reg.list_all.assert_not_called()
        self.reg.select.assert_not_called()

    def test_broken_selection_keeps_last(self):
        self.file.write_text("{")
        self.assertEqual(self.router.active_model_id, EPS)
        self.assertTrue(self.router.catalog_issue())
        self.file.write_text(json.dumps({"live": MORTAL}))
        self.assertEqual(self.router.active_model_id, MORTAL)
        self.assertIsNone(self.router.catalog_issue())

    def test_unreadable_registry(self):
        self.router.get_active_card()
        with patch.object(self.router, "_registry_mod", side_effect=OSError("busy")):
            self.assertEqual(self.router.active_model_id, EPS)
            self.assertEqual(self.router.get_active_card()["family"], "epsilon")
            self.assertTrue(self.router.catalog_issue())
        self.assertIsNone(self.router.catalog_issue())

    def test_failed_warmup(self):
        self.router.set_live_model(MORTAL)
        original = self.file.read_bytes()
        with patch.object(self.router, "_get_local_worker", side_effect=RuntimeError("startup")):
            with self.assertRaises((RuntimeError, ValueError)):
                self.router.set_live_model(EPS, warmup=True)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(self.router.active_model_id, MORTAL)

    def test_missing_card_is_not_mortal(self):
        self.cards.pop(EPS)
        card = self.router.get_active_card()
        self.assertEqual(card["id"], EPS)
        self.assertFalse(card["runnable"])
        self.assertTrue(self.router.catalog_issue())
        with self.assertRaises((RuntimeError, ValueError)):
            self.router._resolve_model_for_players(4)

    def test_purpose_and_test_isolation(self):
        router = engines.LiveEngineRouter(persist_active=False)
        self.cards[MORTAL]["purposes"] = ["review"]
        with self.assertRaises(ValueError):
            router.set_live_model(MORTAL)
        self.cards[MORTAL]["purposes"] = ["live"]
        router.set_live_model(MORTAL)
        self.assertEqual(router.active_model_id, MORTAL)
        self.assertEqual(self.router.active_model_id, EPS)
        self.reg.select.assert_not_called()

    def test_do_not_overwrite_corrupt_selection(self):
        self.file.write_text("{")
        with self.assertRaises(ValueError):
            self.router.set_live_model(MORTAL)
        self.reg.select.assert_not_called()

    def test_invalid_startup_no_false_baseline(self):
        self.file.write_text("{")
        router = engines.LiveEngineRouter()
        self.assertTrue(router.live_snapshot()["issue"])
        self.assertFalse(router.get_active_card()["runnable"])
        self.assertNotEqual(router.active_model_id, MORTAL)
        self.file.write_text(json.dumps({"live": EPS}))
        self.assertEqual(router.live_snapshot()["id"], EPS)

    def test_network_warmup_failure(self):
        self.router._http_client.health.return_value.ok = False
        with self.assertRaises(ValueError):
            self.router.set_live_model(MORTAL, warmup=True)
        self.assertEqual(self.router.active_model_id, EPS)
        self.reg.select.assert_not_called()

    def test_review_does_not_persist_in_test(self):
        router = engines.LiveEngineRouter(persist_active=False)
        self.cards[EPS]["purposes"].append("review")
        result = router.select_role("review", EPS)
        self.assertEqual(result["active"]["review"], EPS)
        self.assertEqual(router.get_catalog()["active"]["review"], EPS)
        self.assertEqual(json.loads(self.file.read_text())["review"], MORTAL)
        self.reg.select.assert_not_called()

    def test_missing_player_count(self):
        self.assertFalse(self.router.supports_players(3))
        with self.assertRaises(ValueError):
            self.router._resolve_model_for_players(3)

    def test_incomplete_card_does_not_hide_healthy_one(self):
        self.cards[MORTAL]["players"] = "bad"
        snap = self.router.live_snapshot()
        self.assertEqual(snap["id"], EPS)
        self.assertEqual([c["id"] for c in snap["available_models"]], [EPS])
        self.assertIsNone(snap["issue"])
        self.assertTrue(snap["warning"])

    def test_model_backend_and_no_implicit_load(self):
        with patch.object(self.router, "_get_local_worker") as start:
            snap = self.router.live_snapshot()
            self.assertEqual((snap["backend"], snap["model_state"]), ("local", "unverified"))
            self.assertEqual(self.router.health().status, "unverified")
            start.assert_not_called()
        self.assertTrue(self.router._uses_http(dict(id="custom", runtime=dict(kind="http"))))
        self.assertFalse(self.router._uses_http(dict(id="mortal-local", runtime=dict(kind="onnx-study"))))

    def test_release_after_inflight_evaluation(self):
        worker = Mock()
        started, release = threading.Event(), threading.Event()
        def wait_for_switch(*args, **kwargs):
            started.set()
            if not release.wait(3):
                raise TimeoutError()
            return dict(engine="v760")
        worker.evaluate.side_effect = wait_for_switch
        self.router._epsilon_workers[EPS] = worker
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.router.evaluate, seat=0, events=[], at_kan_select=True)
            try:
                self.assertTrue(started.wait(2))
                self.router.set_live_model(MORTAL)
                worker.close.assert_not_called()
            finally:
                release.set()
            with self.assertRaises(engines.ModelChanged):
                result.result(timeout=2)
        self.router.shutdown()
        worker.close.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.router.set_live_model(EPS)

    def test_cleanup_failure_does_not_skip_other_workers(self):
        broken, healthy = Mock(), Mock()
        broken.close.side_effect = OSError("test")
        self.router._mortal_workers["test"] = broken
        self.router._epsilon_workers[EPS] = healthy
        with self.assertLogs("consumer.live_engine", level="WARNING"):
            self.router.shutdown()
        self.router.shutdown()
        healthy.close.assert_called_once()
        broken.close.assert_called_once()

    def test_timeout_kills_owned_worker_and_closes_pipes(self):
        import subprocess
        worker = object.__new__(engines._WarmMortalLocalWorker)
        proc = worker._proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [subprocess.TimeoutExpired("test", 1.5), 0]
        worker.close()
        worker.close()
        proc.kill.assert_called_once()
        proc.stdin.close.assert_called_once()
        proc.stdout.close.assert_called_once()

    def test_owned_process_and_pipes_are_released(self):
        import subprocess
        # Only the disposable interpreter created here is passed to the worker.
        with subprocess.Popen([sys.executable, "-B", "-c",
                               "import sys;print('ready',flush=True);sys.stdin.read()"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), b"ready")
                worker = object.__new__(engines._WarmMortalLocalWorker)
                worker._proc = child
                self.router._mortal_workers["test-local"] = worker
                self.router.set_live_model(MORTAL)
                self.assertIsNotNone(child.poll())
                self.assertTrue(child.stdin.closed and child.stdout.closed)
                self.assertIsNone(worker._proc)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_repeated_switches_bound_worker_count(self):
        router = engines.LiveEngineRouter(persist_active=False, initial_model_id=MORTAL)
        module = Mock()
        closed = []
        class Worker:
            def close(self):
                closed.append(1)
        module.EpsilonLocalEngine.side_effect = lambda *a, **kw: Worker()
        with patch.object(router, "_load_engine_file", return_value=module):
            for _ in range(1000):
                router.set_live_model(EPS, warmup=True)
                self.assertEqual(len(router._epsilon_workers), 1)
                router.set_live_model(MORTAL)
                self.assertFalse(router._epsilon_workers)
        router.shutdown()
        self.assertEqual(len(closed), 1000)

    def test_failed_commit_releases_warm_worker(self):
        self.router.set_live_model(MORTAL)
        worker = Mock()
        module = Mock()
        module.EpsilonLocalEngine.return_value = worker
        self.reg.select.side_effect = OSError("read only")
        with patch.object(self.router, "_load_engine_file", return_value=module), self.assertRaises(ValueError):
            self.router.set_live_model(EPS, warmup=True)
        self.assertEqual(self.router.active_model_id, MORTAL)
        worker.close.assert_called_once()
        self.assertFalse(self.router._epsilon_workers)

    def test_slow_worker_does_not_block_snapshot(self):
        self.router.set_live_model(MORTAL)
        started, release = threading.Event(), threading.Event()
        def start(*args, **kwargs):
            started.set()
            if not release.wait(4):
                raise TimeoutError("worker did not receive release")
            return Mock()
        module = Mock()
        module.EpsilonLocalEngine.side_effect = start
        with patch.object(self.router, "_load_engine_file", return_value=module), ThreadPoolExecutor(2) as pool:
            change = pool.submit(self.router.set_live_model, EPS, warmup=True)
            try:
                self.assertTrue(started.wait(2))
                view = pool.submit(self.router.live_snapshot).result(timeout=1)
                self.assertEqual(view["id"], MORTAL)
            finally:
                release.set()
            self.assertEqual(change.result()["live_engine"], EPS)
        self.router.shutdown()

    def test_recover_local_without_changing_selection(self):
        bad, good = Mock(), Mock()
        bad.evaluate.side_effect = TimeoutError("stalled")
        good.evaluate.return_value = {"engine": "v760", "actions": {}}
        self.router._epsilon_workers[EPS] = bad
        module = Mock()
        module.EpsilonLocalEngine.return_value = good
        with patch.object(self.router, "_load_engine_file", return_value=module):
            with self.assertRaises(TimeoutError):
                self.router.evaluate(seat=0, events=[], at_kan_select=True)
            self.assertTrue(self.router.live_snapshot()["issue"])
            self.assertFalse(self.router.health().ok)
            bad.close.assert_called_once()
            self.assertEqual(self.router.evaluate(seat=0, events=[], at_kan_select=True).engine, "v760")
            self.assertEqual(self.router.live_snapshot()["model_state"], "responded")
            self.assertTrue(self.router.health().ok)
        state = self.router.live_snapshot()
        self.assertEqual(state["id"], EPS)
        self.assertIsNone(state["issue"])
        self.assertEqual(state["performance"]["failures"], 1)
        self.assertEqual(state["last_engine"], "v760")
        self.reg.select.assert_not_called()

    def test_fallback_reported_until_service_recovers(self):
        self.router.set_live_model(MORTAL)
        remote = self.router._http_client
        remote.evaluate.side_effect = [ConnectionRefusedError(), Mock(engine="Mortal", raw={})]
        worker = Mock()
        worker.evaluate.return_value = dict(engine="local-onnx")
        with patch.object(self.router, "_find_fallback_onnx", return_value=dict(id="local")), \
             patch.object(self.router, "_get_local_worker", return_value=worker):
            self.router.evaluate(seat=0, events=[])
            state = self.router.live_snapshot()
            self.assertEqual(state["id"], MORTAL)
            self.assertEqual(state["last_engine"], "local-onnx")
            self.assertTrue(state["fallback"])
            self.router.evaluate(seat=0, events=[])
            self.assertIsNone(self.router.live_snapshot()["fallback"])
            self.assertEqual(self.router.live_snapshot()["performance"]["fallbacks"], 1)

    def test_retired_client_waits_for_last_user(self):
        self.router.set_live_model(MORTAL)
        old, new = self.router._http_client, Mock()
        busy, release = threading.Event(), threading.Event()
        def wait(**kwargs):
            busy.set()
            release.wait(3)
            raise ConnectionRefusedError()
        old.evaluate.side_effect = wait
        with patch.object(self.router, "_build_http_client", return_value=new), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.router.evaluate, seat=0, events=[])
            try:
                self.assertTrue(busy.wait(2))
                self.router.update_http_config(base_url="http://localhost:51001")
                old.close.assert_not_called()
            finally:
                release.set()
            with self.assertRaises(engines.ModelChanged):
                future.result(timeout=2)
        old.close.assert_called_once()
        self.assertEqual(self.router._sidecar_offline_until, 0)
        self.assertFalse(self.router._http_users)
        self.assertEqual(self.router.live_snapshot()["performance"]["discarded"], 1)
        self.router.shutdown()
        self.router.shutdown()
        new.close.assert_called_once()

    def test_change_during_local_evaluation(self):
        worker = Mock()
        def switch(*args, **kwargs):
            self.router.set_live_model(MORTAL)
            return dict(engine="old")
        worker.evaluate.side_effect = switch
        self.router._epsilon_workers[EPS] = worker
        with self.assertRaises(engines.ModelChanged):
            self.router.evaluate(seat=0, events=[], at_kan_select=True)
        snap = self.router.live_snapshot()
        self.assertEqual(snap["id"], MORTAL)
        self.assertIsNone(snap["last_engine"])
        self.assertEqual(snap["performance"]["discarded"], 1)

    def test_bounded_latency_window(self):
        self.router.set_live_model(MORTAL)
        with patch.object(self.router, "_evaluate_once", return_value=Mock(engine="Mortal", raw={})), \
             patch.object(self.router, "_sync_selection"):
            for _ in range(2000):
                self.router.evaluate(seat=0, events=[])
        perf = self.router.live_snapshot()["performance"]
        self.assertEqual(perf["samples"], 128)
        self.assertEqual(perf["calls"], 2000)
        self.assertGreaterEqual(perf["p95_ms"], 0)
        self.router.set_live_model(EPS)
        self.assertEqual(self.router.live_snapshot()["performance"]["samples"], 0)

    def test_invalid_endpoint_and_constructor_failure(self):
        old = self.router._http_client
        url = self.router._mortal_url
        for val in (-1, 0, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.router.update_http_config(timeout_sec=val)
        with patch.object(self.router, "_build_http_client", side_effect=OSError("busy")):
            with self.assertRaises(OSError):
                self.router.update_http_config(base_url="http://localhost:51002")
        self.assertEqual(self.router._mortal_url, url)
        self.assertIs(self.router._http_client, old)
        old.close.assert_not_called()

    def test_config_reload_and_repair(self):
        from backend.monitor import MonitorController
        import os
        c = MonitorController.__new__(MonitorController)
        c._lock = threading.RLock()
        c.config = Mock(mortal_url=self.router._mortal_url, mortal_timeout_sec=5.)
        c.mortal_client = self.router
        c._service_stamp = c._service_warning = None
        c._service_defaults = c._last_service_values = (c.config.mortal_url, 5.)
        c.invalidate_recommendation = Mock()
        config = self.file.parent / "test.yaml"
        service = dict(port=52000, monitor_port=52001, proxy_port=52002, mortal_port=52003,
                       heartbeat_timeout_s=10, event_timeout_s=12, core_runtime_root=".", releases_root=".",
                       mortal_timeout_sec=4)
        config.write_text(json.dumps(dict(service=service)))
        with patch.dict(os.environ, {"RIICHI_CONFIG": str(config)}, clear=True), \
             patch.object(self.router, "_build_http_client", side_effect=lambda: Mock()):
            c._poll_model_config()
            self.assertEqual(c.config.mortal_url, "http://127.0.0.1:52003")
            self.assertEqual(c.config.mortal_timeout_sec, 4)
            c._poll_model_config()
            c.invalidate_recommendation.assert_called_once()
            config.write_text("service: [")
            c._poll_model_config()
            self.assertTrue(c._service_warning)
            self.assertEqual(c.config.mortal_timeout_sec, 4)
            config.write_text(json.dumps(dict(service=service)))
            os.environ.update(MORTAL_URL="http://localhost:52004", RIICHI_MORTAL_TIMEOUT_SEC="2.5")
            c._poll_model_config()
            self.assertIsNone(c._service_warning)
            self.assertEqual(c.config.mortal_url, "http://localhost:52004")
            self.assertEqual(c.config.mortal_timeout_sec, 2.5)
            self.assertEqual(c.invalidate_recommendation.call_count, 2)

    def test_worker_silent_pipe_has_deadline(self):
        reader = engines._WarmMortalLocalWorker.__new__(engines._WarmMortalLocalWorker)
        reader.model_id = "offline"
        release = threading.Event()
        def blocked():
            release.wait(3)
            yield "{}"
        reader._proc = Mock(stdout=blocked())
        try:
            with self.assertRaises(TimeoutError):
                reader._read_json(.02)
        finally:
            release.set()

    def test_partial_file_does_not_select_baseline(self):
        self.file.write_text(json.dumps({"review": MORTAL}))
        self.assertEqual(self.router.active_model_id, EPS)
        self.assertTrue(self.router.live_snapshot()["issue"])
        self.file.write_text(json.dumps({"live": EPS, "review": MORTAL}))
        self.assertIsNone(self.router.live_snapshot()["issue"])

    def test_concurrent_external_selection_wins(self):
        def external_write(**kwargs):
            self.file.write_text(json.dumps({"live": EPS, "review": EPS}))
            return Mock(ok=True)
        self.router._http_client.health.side_effect = external_write
        with self.assertRaises(ValueError):
            self.router.set_live_model(MORTAL, warmup=True)
        self.reg.select.assert_not_called()
        self.assertEqual(self.router.active_model_id, EPS)
        self.assertEqual(json.loads(self.file.read_text())["review"], EPS)

    def test_monitor_switch_does_not_hold_status_lock(self):
        from backend.monitor import MonitorController
        c = MonitorController.__new__(MonitorController)
        c.mortal_client = self.router
        c._lock = threading.RLock()
        c._model_revision = self.router.revision
        c.invalidate_recommendation = Mock()
        c.config = Mock()
        entered, release = threading.Event(), threading.Event()
        def health(**kwargs):
            entered.set()
            return Mock(ok=release.wait(3))
        self.router._http_client.health.side_effect = health
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(c.update_config, {"live_model_id": MORTAL})
            try:
                self.assertTrue(entered.wait(2))
                acquired = c._lock.acquire(timeout=.2)
                if acquired:
                    c._lock.release()
                self.assertTrue(acquired)
                self.assertEqual(self.router.live_snapshot()["id"], EPS)
            finally:
                release.set()
            task.result(timeout=2)
        self.assertEqual(self.router.live_snapshot()["id"], MORTAL)
        c.invalidate_recommendation.assert_called_once()

    def test_selection_preserves_other_roles(self):
        self.router.set_live_model(MORTAL)
        self.router.set_live_model(EPS)
        self.assertEqual(json.loads(self.file.read_text()), {"live": EPS, "review": MORTAL})


if __name__ == "__main__":
    unittest.main()
