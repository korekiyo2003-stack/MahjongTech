"""Unified Live Engine Router for Consumer (:8780) & HUD.

Unlocks live selection across all verified models in D:\\AImajon\\RIICHI-MODELS:
  - mortal-v3-b40c192        (HTTP sidecar :8790, ONNX v3 + tenpai/grp)
  - mortal-s42               (PyTorch v4 via warm mortal_local.py worker)
  - mortal-s42-onnx          (ONNX v4 via warm mortal_local.py worker)
  - epsilon-prism-4p-v760    (Java 21 + libtorch PRISM 4P via EpsilonLocalEngine)
  - epsilon-prism-3p-u3-v413 (Java 21 + libtorch PRISM 3P Sanma via EpsilonLocalEngine)
  - Any user-imported onnx-mortal or epsilon-snapshot model
"""
from __future__ import annotations

import importlib.util as _importlib_util
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_logger = logging.getLogger("consumer.live_engine")

_DATA_HOME = Path(os.environ.get("MAHJONGTECH_HOME") or (Path(os.environ.get("LOCALAPPDATA", ".")) / "MahjongTech" / "Consumer"))
_VENDOR_ROOT = Path(__file__).resolve().parents[1] / "vendor"
_MODELS_ROOT = Path(os.environ.get("MODELS_DIR") or os.environ.get("RIICHI_MODELS") or (_DATA_HOME / "models"))
_ENGINES_DIR = _MODELS_ROOT / "_engines"
_LAB_PY = Path(sys.executable)

for _p in (_ENGINES_DIR, _VENDOR_ROOT):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mortal_integration.mortal_client import (  # noqa: E402
    MortalClient,
    MortalClientConfig,
    MortalHealthStatus,
    MortalInferenceResponse,
)

DEFAULT_LIVE_MODEL_ID = "mortal-v3-b40c192"


def _infer_players_from_events(events: Sequence[str]) -> int:
    for raw in reversed(events):
        try:
            obj = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except Exception:
            continue
        tp = obj.get("type")
        if tp in ("nukidora", "kita", "nuki"):
            return 3
        if tp == "start_kyoku":
            sc = obj.get("scores") or []
            th = obj.get("tehais") or []
            if len(sc) == 3 or len(th) == 3:
                return 3
            return 4
    return 4


class _WarmMortalLocalWorker:
    """Persistent subprocess running RIICHI-MODELS/_engines/mortal_local.py serve."""

    def __init__(self, model_id: str, py_exe: Optional[Path] = None) -> None:
        self.model_id = model_id
        self.py_exe = Path(py_exe or (_LAB_PY if _LAB_PY.is_file() else sys.executable))
        self.script = _ENGINES_DIR / "mortal_local.py"
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self.engine_tag = f"{model_id} (Local)"
        self.load_ms = 0
        self._start()

    def _start(self) -> None:
        self.close()
        env = {**os.environ, "RIICHI_MODELS": str(_MODELS_ROOT)}
        cmd = [str(self.py_exe), "-X", "utf8", str(self.script), "serve", "--model", self.model_id]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        ready = self._read_json(timeout_sec=30.0)
        if not ready.get("ready"):
            raise RuntimeError(f"mortal_local worker {self.model_id} failed to start: {ready}")
        self.engine_tag = str(ready.get("engine") or self.engine_tag)
        self.load_ms = int(ready.get("load_ms") or 0)

    def _read_json(self, timeout_sec: float = 12.0) -> Dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        deadline = time.perf_counter() + float(timeout_sec)
        tail: List[str] = []
        while time.perf_counter() < deadline:
            if self._proc.poll() is not None:
                rem = self._proc.stdout.read() or ""
                tail.extend(rem.splitlines())
                raise RuntimeError(f"mortal_local exited ({self._proc.returncode}): {' | '.join(tail[-3:])}")
            line = self._proc.stdout.readline()
            if not line:
                time.sleep(0.01)
                continue
            s = line.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    return json.loads(s)
                except Exception:
                    pass
            if s:
                tail.append(s[:160])
        raise TimeoutError(f"mortal_local worker {self.model_id} timeout ({timeout_sec:.1f}s)")

    def evaluate(
        self,
        seat: int,
        events: Sequence[str],
        *,
        at_kan_select: bool = False,
        timeout: float = 10.0,
    ) -> Dict[str, Any]:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start()
            payload = json.dumps(
                {"seat": int(seat), "events": list(events), "at_kan_select": bool(at_kan_select)},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            try:
                assert self._proc is not None and self._proc.stdin is not None
                self._proc.stdin.write(payload + "\n")
                self._proc.stdin.flush()
                out = self._read_json(timeout_sec=max(2.0, float(timeout)))
            except Exception:
                self._start()
                assert self._proc is not None and self._proc.stdin is not None
                self._proc.stdin.write(payload + "\n")
                self._proc.stdin.flush()
                out = self._read_json(timeout_sec=max(2.0, float(timeout)))
            if out.get("error"):
                raise RuntimeError(f"{self.model_id}: {out['error']}")
            return out

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


class LiveEngineRouter:
    """Drop-in replacement for MortalClient supporting dynamic switching across all models."""

    def __init__(
        self,
        mortal_url: str = "http://127.0.0.1:8790",
        *,
        timeout_sec: float = 5.0,
        persist_active: bool = True,
        initial_model_id: Optional[str] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._mortal_url = str(mortal_url or "http://127.0.0.1:8790")
        self._timeout_sec = float(timeout_sec or 5.0)
        self._persist_active = bool(persist_active)
        self._http_client = self._build_http_client()
        self._mortal_workers: Dict[str, _WarmMortalLocalWorker] = {}
        self._epsilon_workers: Dict[str, Any] = {}
        self._active_model_id: str = str(initial_model_id or self._read_active_live_id())
        self._last_tenpai_ok_at: float = 0.0
        self._tenpai_probe_fail_until: float = 0.0

    def _build_http_client(self) -> MortalClient:
        return MortalClient(
            MortalClientConfig(
                base_url=self._mortal_url,
                timeout_sec=self._timeout_sec,
                max_retries=0,
            )
        )

    def update_http_config(self, *, base_url: Optional[str] = None, timeout_sec: Optional[float] = None) -> None:
        with self._lock:
            changed = False
            if base_url and base_url != self._mortal_url:
                self._mortal_url = str(base_url)
                changed = True
            if timeout_sec and float(timeout_sec) > 0 and float(timeout_sec) != self._timeout_sec:
                self._timeout_sec = float(timeout_sec)
                changed = True
            if changed:
                self._http_client = self._build_http_client()

    def _load_engine_file(self, cache_key: str, filename: str):
        if cache_key in sys.modules:
            return sys.modules[cache_key]
        path = _ENGINES_DIR / filename
        spec = _importlib_util.spec_from_file_location(cache_key, str(path))
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load engine module from {path}")
        mod = _importlib_util.module_from_spec(spec)
        sys.modules[cache_key] = mod
        spec.loader.exec_module(mod)
        return mod

    def _registry_mod(self):
        return self._load_engine_file("riichi_models_registry", "registry.py")

    def _read_active_live_id(self) -> str:
        try:
            reg = self._registry_mod()
            act = reg.active()
            mid = str(act.get("live") or DEFAULT_LIVE_MODEL_ID).strip()
            return mid or DEFAULT_LIVE_MODEL_ID
        except Exception:
            return DEFAULT_LIVE_MODEL_ID

    def _sync_from_disk_if_persistent(self) -> None:
        if not self._persist_active:
            return
        disk_id = self._read_active_live_id()
        with self._lock:
            if disk_id and disk_id != self._active_model_id:
                self._active_model_id = disk_id

    @property
    def active_model_id(self) -> str:
        self._sync_from_disk_if_persistent()
        with self._lock:
            return self._active_model_id

    def get_catalog(self) -> Dict[str, Any]:
        reg = self._registry_mod()
        cat = reg.list_all()
        if not self._persist_active:
            cat["active"] = {**cat.get("active", {}), "live": self._active_model_id}
        else:
            with self._lock:
                self._active_model_id = str(cat.get("active", {}).get("live") or DEFAULT_LIVE_MODEL_ID)
        cat["live_engine"] = self._active_model_id
        return cat

    def get_active_card(self) -> Dict[str, Any]:
        mid = self.active_model_id
        try:
            reg = self._registry_mod()
            for m in reg.list_all().get("models", []):
                if m.get("id") == mid:
                    return m
        except Exception:
            pass
        return {
            "id": mid,
            "name": "Mortal v3 · b40c192",
            "family": "mortal",
            "players": 4,
            "runnable": True,
        }

    def list_live_models(self) -> List[Dict[str, Any]]:
        try:
            cat = self.get_catalog()
            out = []
            for m in cat.get("models", []):
                purposes = m.get("purposes") or []
                if "live" in purposes or m.get("runnable"):
                    out.append(
                        {
                            "id": m["id"],
                            "name": m.get("name", m["id"]),
                            "family": m.get("family", "mortal"),
                            "players": int(m.get("players") or 4),
                            "runnable": bool(m.get("runnable")),
                            "installed": bool(m.get("installed")),
                            "role": m.get("role", ""),
                            "version": m.get("version", ""),
                            "imported": bool(m.get("imported")),
                        }
                    )
            return out
        except Exception:
            return [
                {
                    "id": DEFAULT_LIVE_MODEL_ID,
                    "name": "Mortal v3 · b40c192",
                    "family": "mortal",
                    "players": 4,
                    "runnable": True,
                    "installed": True,
                    "role": "现役基线",
                    "version": "mortal3-b40c192",
                    "imported": False,
                }
            ]

    def set_live_model(self, model_id: str, *, warmup: bool = False) -> Dict[str, Any]:
        mid = str(model_id or "").strip()
        if not mid:
            raise ValueError("model_id is required")
        reg = self._registry_mod()
        try:
            card = reg.find(mid)
        except SystemExit as exc:
            raise ValueError(f"Unknown live model '{mid}': {exc}") from exc
        if not card.get("installed") or not card.get("runnable"):
            raise ValueError(f"Model '{mid}' is not installed/runnable")
        if self._persist_active:
            reg.select("live", mid)
        with self._lock:
            self._active_model_id = mid
        if warmup and mid != DEFAULT_LIVE_MODEL_ID:
            self._get_local_worker(card)
        return {
            "ok": True,
            "live_engine": mid,
            "card": card,
        }

    def supports_players(self, num_players: int) -> bool:
        n = int(num_players or 4)
        if n == 4:
            return True
        if n == 3:
            return any(int(m.get("players") or 4) == 3 and m.get("runnable") for m in self.list_live_models())
        return False

    def _resolve_model_for_players(self, num_players: int) -> tuple[Dict[str, Any], Optional[str]]:
        active_card = self.get_active_card()
        active_players = int(active_card.get("players") or 4)
        if active_players == num_players:
            return active_card, None
        models = self.get_catalog().get("models", [])
        cand = next((m for m in models if int(m.get("players") or 4) == num_players and m.get("runnable")), None)
        if cand is not None:
            return cand, f"active={active_card.get('id')} ({active_players}P) -> auto_compat={cand.get('id')} ({num_players}P)"
        return active_card, None

    def _get_local_worker(self, card: Dict[str, Any]) -> Any:
        mid = str(card["id"])
        fam = str(card.get("family") or "mortal")
        with self._lock:
            if fam == "epsilon":
                w = self._epsilon_workers.get(mid)
                if w is None:
                    eps_mod = self._load_engine_file("riichi_models_epsilon_local", "epsilon_local.py")
                    w = eps_mod.EpsilonLocalEngine(mid, verify=True)
                    self._epsilon_workers[mid] = w
                return w
            w = self._mortal_workers.get(mid)
            if w is None:
                w = _WarmMortalLocalWorker(mid)
                self._mortal_workers[mid] = w
            return w

    def _maybe_fetch_tenpai(self, seat: int, events: Sequence[str], num_players: int, budget_sec: float) -> Dict[str, Any]:
        now = time.time()
        if num_players != 4 or now < self._tenpai_probe_fail_until:
            return {}
        try:
            resp = self._http_client.evaluate(
                seat=seat,
                events=events,
                at_kan_select=False,
                timeout=max(0.25, min(0.55, budget_sec)),
            )
            self._last_tenpai_ok_at = now
            return dict(resp.tenpai or {})
        except Exception:
            self._tenpai_probe_fail_until = now + 8.0
            return {}

    def _to_inference_response(
        self,
        raw: Dict[str, Any],
        *,
        seat: int,
        events: Sequence[str],
        roundtrip_ms: float,
        tenpai_override: Optional[Dict[str, Any]] = None,
    ) -> MortalInferenceResponse:
        tenpai = dict(tenpai_override or raw.get("tenpai") or {})
        actions = dict(raw.get("actions") or {})
        best_action = str(raw.get("best_action") or "pass")
        if best_action not in actions and actions:
            best_action = max(actions.items(), key=lambda kv: float(kv[1].get("q_raw", 0.0)))[0]
        return MortalInferenceResponse(
            engine=str(raw.get("engine") or raw.get("model_id") or self.active_model_id),
            seat=int(raw.get("seat", seat)),
            event_count=int(raw.get("event_count", len(events))),
            skipped_events=int(raw.get("skipped_events", 0)),
            skipped_detail=list(raw.get("skipped_detail", [])),
            self_view=dict(raw.get("self_view") or {}),
            best_action=best_action,
            actions=actions,
            tenpai=tenpai,
            engine_latency_ms=float(raw.get("latency_ms", roundtrip_ms)),
            roundtrip_latency_ms=round(roundtrip_ms, 2),
            raw=dict(raw),
        )

    def evaluate(
        self,
        *,
        seat: int,
        events: Sequence[str],
        at_kan_select: bool = False,
        timeout: Optional[float] = None,
    ) -> MortalInferenceResponse:
        t0 = time.perf_counter()
        eff_timeout = float(timeout or self._timeout_sec or 5.0)
        num_players = _infer_players_from_events(events)
        card, fallback_note = self._resolve_model_for_players(num_players)
        mid = str(card.get("id") or DEFAULT_LIVE_MODEL_ID)
        rt_kind = str((card.get("runtime") or {}).get("kind") or "http")

        if mid == DEFAULT_LIVE_MODEL_ID or rt_kind == "http":
            try:
                resp = self._http_client.evaluate(
                    seat=seat,
                    events=events,
                    at_kan_select=at_kan_select,
                    timeout=eff_timeout,
                )
                if fallback_note and isinstance(resp.raw, dict):
                    resp.raw["fallback_note"] = fallback_note
                return resp
            except Exception as exc:
                _logger.warning("HTTP 8790 sidecar evaluate failed (%s), checking local ONNX fallback", exc)
                fallback_onnx = next(
                    (
                        m
                        for m in self.get_catalog().get("models", [])
                        if m.get("family") == "mortal"
                        and m.get("id") != DEFAULT_LIVE_MODEL_ID
                        and m.get("runnable")
                    ),
                    None,
                )
                if fallback_onnx is None:
                    raise
                worker = self._get_local_worker(fallback_onnx)
                raw = worker.evaluate(seat, events, at_kan_select=at_kan_select, timeout=max(eff_timeout, 8.0))
                raw["fallback_note"] = f"8790 offline -> {fallback_onnx['id']}"
                return self._to_inference_response(
                    raw,
                    seat=seat,
                    events=events,
                    roundtrip_ms=(time.perf_counter() - t0) * 1000.0,
                )

        worker = self._get_local_worker(card)
        eval_timeout = max(eff_timeout, 12.0 if card.get("family") == "epsilon" else 8.0)
        raw = worker.evaluate(seat, events, at_kan_select=at_kan_select, timeout=eval_timeout)
        if fallback_note:
            raw["fallback_note"] = fallback_note
        tenpai_info = self._maybe_fetch_tenpai(seat, events, num_players, budget_sec=0.35) if not at_kan_select else {}
        return self._to_inference_response(
            raw,
            seat=seat,
            events=events,
            roundtrip_ms=(time.perf_counter() - t0) * 1000.0,
            tenpai_override=tenpai_info,
        )

    def health(self, timeout: Optional[float] = None) -> MortalHealthStatus:
        card = self.get_active_card()
        mid = str(card.get("id") or DEFAULT_LIVE_MODEL_ID)
        t0 = time.perf_counter()
        if mid == DEFAULT_LIVE_MODEL_ID:
            return self._http_client.health(timeout=timeout)
        ok = bool(card.get("runnable")) and bool(card.get("installed"))
        return MortalHealthStatus(
            ok=ok,
            status="ok" if ok else "unavailable",
            engine=f"{card.get('name', mid)} ({card.get('family')}/{card.get('players')}P)",
            strength_tier=str(card.get("version") or mid),
            mortal_onnx=ok,
            tenpai_onnx=False,
            tenpai_tag="local_engine",
            onnxruntime=str((card.get("runtime") or {}).get("kind") or "local"),
            providers=["CPUExecutionProvider"],
            intra_op_threads=4,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    def shutdown(self) -> None:
        with self._lock:
            for w in list(self._mortal_workers.values()):
                try:
                    w.close()
                except Exception:
                    pass
            self._mortal_workers.clear()
            for w in list(self._epsilon_workers.values()):
                try:
                    w.close()
                except Exception:
                    pass
            self._epsilon_workers.clear()
