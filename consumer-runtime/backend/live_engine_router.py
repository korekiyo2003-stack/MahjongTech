"""Unified Live Engine Router for Consumer (:8780) & HUD.

Select installed models from the configured library.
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
from collections import deque
from contextlib import contextmanager
import math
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
_STUDY_DIR = Path(__file__).resolve().parents[2] / "study"
_MODELS_ROOT = Path(os.environ.get("RIICHI_MODELS") or os.environ.get("MODELS_DIR") or (_DATA_HOME / "models"))
# Registry, Java bridge and child workers all read the same root.
_MODELS_ROOT = _MODELS_ROOT.expanduser().absolute()
os.environ["RIICHI_MODELS"] = str(_MODELS_ROOT)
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

from backend.hud_config import MORTAL_URL, SERVICE, validate_endpoint
from backend.service_health import atomic_text, faults, model_ready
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
    """Persistent subprocess running mortal_local.py serve."""

    def __init__(self, model_id: str, py_exe: Optional[Path] = None) -> None:
        self.model_id = model_id
        self.py_exe = Path(py_exe or (_LAB_PY if _LAB_PY.is_file() else sys.executable))
        eng_script = _ENGINES_DIR / "mortal_local.py"
        study_script = _STUDY_DIR / "mortal_local.py"
        self._is_study_script = study_script.is_file() and (
            not eng_script.is_file() or model_id == DEFAULT_LIVE_MODEL_ID)
        self.script = study_script if self._is_study_script else eng_script
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self.engine_tag = f"{model_id} (Local)"
        self.load_ms = 0
        self._start()

    def _start(self) -> None:
        self.close()
        if not self.script.is_file():
            raise FileNotFoundError(f"mortal_local.py not found: {self.script}")
        env = {**os.environ, "RIICHI_MODELS": str(_MODELS_ROOT), "MODELS_DIR": str(_MODELS_ROOT)}
        if self._is_study_script:
            boot = (
                "import sys, pathlib; "
                f"sd = {repr(str(self.script.parent))}; "
                "sys.path.insert(0, sd); "
                "import mortal_local; "
                "mortal_local.RUNTIME = pathlib.Path(sd); "
                "sys.exit(mortal_local.main())"
            )
            cmd = [str(self.py_exe), "-X", "utf8", "-c", boot, "serve", "--model", self.model_id]
        else:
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
        try:
            ready = self._read_json(timeout_sec=30.0)
            if not ready.get("ready"):
                raise RuntimeError(f"mortal_local worker {self.model_id} failed to start")
            self.engine_tag = str(ready.get("engine") or self.engine_tag)
            self.load_ms = int(ready.get("load_ms") or 0)
        except Exception:
            self.close()
            raise

    def _read_json(self, timeout_sec: float = 12.0) -> Dict[str, Any]:
        # readline itself can block indefinitely, even after a deadline has elapsed.
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        result = []
        def read_response():
            try:
                for line in proc.stdout:
                    if not line.lstrip().startswith("{"):
                        continue
                    try:
                        payload = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(payload, dict):
                        result.append(payload)
                        return
            except (ValueError, OSError):
                return
        reader = threading.Thread(target=read_response, daemon=True, name="model-response")
        reader.start()
        reader.join(timeout=timeout_sec)
        if reader.is_alive():
            raise TimeoutError(f"mortal_local worker {self.model_id} timeout ({timeout_sec:.1f}s)")
        if not result:
            raise EOFError(f"mortal_local worker {self.model_id} closed its output")
        return result[0]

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
            except TimeoutError:
                self.close()
                raise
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
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            _logger.warning("Worker stdin close failed", exc_info=True)
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except (OSError, subprocess.TimeoutExpired):
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=1)
        self._proc = None
        if proc.stdout:
            proc.stdout.close()


class ModelChanged(RuntimeError):
    """A result completed after its selected engine was replaced."""


class LiveEngineRouter:
    """Drop-in replacement for MortalClient supporting dynamic switching across all models."""

    def __init__(
        self,
        mortal_url: str = MORTAL_URL,
        *,
        timeout_sec: Optional[float] = None,
        persist_active: bool = True,
        initial_model_id: Optional[str] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._mortal_url, _, self._timeout_sec = validate_endpoint(
            mortal_url, SERVICE["mortal_timeout_sec"] if timeout_sec is None else timeout_sec, SERVICE)
        self._persist_active = bool(persist_active)
        self._http_client = self._build_http_client()
        self._mortal_workers: Dict[str, _WarmMortalLocalWorker] = {}
        self._epsilon_workers: Dict[str, Any] = {}
        self._selection_lock = threading.Lock()
        self._evaluate_lock = threading.Lock()
        self._http_users = {}
        self._revision = 0
        self._samples = deque(maxlen=128)
        self._calls = self._failures = self._fallbacks = self._discarded = 0
        self._last_engine = self._runtime_error = self._fallback_note = None
        self._worker_lock = threading.Lock()
        self._worker_users = 0
        self._warm_thread = None
        self._warm_result = None
        self._warm_fallback = None
        self._retire_pending = False
        self._closed = False
        self._selection_seen = False
        self._selection_error = None
        self._last_cards = []
        self._roles = {}
        self._active_model_id = DEFAULT_LIVE_MODEL_ID
        self._sync_selection()
        self._retire_pending = False
        if self._selection_error:
            self._active_model_id = ""
        if initial_model_id:
            self._active_model_id = str(initial_model_id)
        self._last_tenpai_ok_at: float = 0.0
        self._tenpai_probe_fail_until: float = 0.0
        self._sidecar_offline_until: float = 0.0

    @staticmethod
    def _is_standalone_consumer() -> bool:
        return not (_ENGINES_DIR / "registry.py").is_file()

    @staticmethod
    def _is_connection_refused(exc: Exception) -> bool:
        cur: Optional[BaseException] = exc
        while cur is not None:
            if isinstance(cur, ConnectionRefusedError):
                return True
            msg = str(cur)
            if "10061" in msg or "Connection refused" in msg or "actively refused" in msg or "NewConnectionError" in msg:
                return True
            cur = cur.__cause__ or cur.__context__
        return False

    def _build_http_client(self) -> MortalClient:
        client = MortalClient(
            MortalClientConfig(
                base_url=self._mortal_url,
                timeout_sec=self._timeout_sec,
                max_retries=0,
            )
        )

        client.health_validator = model_ready
        return client

    def _reset_metrics(self):
        self._revision += 1
        self._warm_result = self._warm_fallback = None
        self._samples.clear()
        self._calls = self._failures = self._fallbacks = self._discarded = 0
        self._last_engine = self._runtime_error = self._fallback_note = None

    @staticmethod
    def _close_client(client):
        try:
            client.close()
        except Exception:
            _logger.warning("Model client cleanup failed", exc_info=True)

    def _http_call(self, method, **kwargs):
        with self._lock:
            client = self._http_client
            self._http_users[client] = self._http_users.get(client, 0) + 1
        try:
            result = getattr(client, method)(**kwargs)
        except Exception as exc:
            if client is not self._http_client:
                raise ModelChanged("模型服务配置已刷新") from exc
            raise
        else:
            if client is not self._http_client:
                raise ModelChanged("模型服务配置已刷新")
            return result
        finally:
            with self._lock:
                self._http_users[client] -= 1
                release = not self._http_users[client]
                if release:
                    del self._http_users[client]
                retired = client is not self._http_client
            if release and retired:
                self._close_client(client)

    def update_http_config(self, *, base_url=None, timeout_sec=None):
        with self._lock:
            if self._closed:
                raise RuntimeError("Model router is closed")
            url, _, timeout = validate_endpoint(
                self._mortal_url if base_url is None else base_url,
                self._timeout_sec if timeout_sec is None else timeout_sec, SERVICE)
            old = self._mortal_url, self._timeout_sec
            if (url, timeout) == old:
                return False
            self._mortal_url, self._timeout_sec = url, timeout
            try:
                replacement = self._build_http_client()
            except Exception:
                self._mortal_url, self._timeout_sec = old
                raise
            prior, self._http_client = self._http_client, replacement
            release = prior is not replacement and prior not in self._http_users
            self._sidecar_offline_until = self._tenpai_probe_fail_until = self._last_tenpai_ok_at = 0.
            self._reset_metrics()
        if release:
            self._close_client(prior)
        return True

    def _load_engine_file(self, cache_key: str, filename: str | Path):
        if cache_key in sys.modules:
            cached = sys.modules[cache_key]
            if getattr(cached, "__file__", None):
                return cached
            sys.modules.pop(cache_key, None)
        path = _ENGINES_DIR / filename
        if not path.is_file():
            raise ImportError(f"Engine module file not found: {path}")
        spec = _importlib_util.spec_from_file_location(cache_key, str(path))
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load engine module from {path}")
        mod = _importlib_util.module_from_spec(spec)
        sys.modules[cache_key] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(cache_key, None)
            raise
        return mod

    def _registry_mod(self):
        return self._load_engine_file("riichi_models_registry", "registry.py")

    _EPSILON_DESKTOP_SPECS = (
        dict(
            id="epsilon-prism-4p-v760",
            name="Epsilon-Prism v760",
            version="v760",
            players=4,
            file="epsilon-prism-v760.zip",
            sha256="d1c269fbbd4153ec4840fe3950cbd62fd14874bbdd263ebd377c7ae38cc48239",
            jar="epsilon-prism-4p-v760.jar",
        ),
        dict(
            id="epsilon-prism-3p-u3-v413",
            name="Epsilon-Prism 3P u3-v413",
            version="u3-v413",
            players=3,
            file="epsilon-prism-3p-u3-v413.zip",
            sha256="63094459e10727f0d214e89a298462bc5bc4eda01610d59d6bdf915f09a95952",
            jar="epsilon-prism-3p-u3-v413.jar",
        ),
    )

    @classmethod
    def _deployed_epsilons(cls):
        if not _MODELS_ROOT.is_dir():
            return []
        runtime = _MODELS_ROOT / "_runtime"
        found = {}
        for mark in sorted(_MODELS_ROOT.glob("*/hud-enabled.json")):
            try:
                meta = json.loads(mark.read_text("utf-8-sig"))
                file = meta["file"]
                if not isinstance(file, str) or not file or Path(file).name != file:
                    continue
                players = int(meta["players"])
                sha = str(meta["sha256"]).lower()
                spec = next(
                    (s for s in cls._EPSILON_DESKTOP_SPECS
                     if s["players"] == players and s["sha256"] == sha and s["file"] == file),
                    None,
                )
                if spec is None:
                    continue
                archive = mark.parent / file
                ready = all(
                    p.is_file()
                    for p in (
                        archive,
                        runtime / spec["jar"],
                        *(runtime / "jdk-21.0.13.1+2" / "bin" / name for name in ("java.exe", "javac.exe")),
                    )
                )
                found[spec["id"]] = dict(
                    id=spec["id"],
                    family="epsilon",
                    players=spec["players"],
                    name=spec["name"],
                    version=spec["version"],
                    installed=archive.is_file(),
                    runnable=ready,
                    purposes=["live"],
                    runtime={"kind": "epsilon-desktop"},
                    archive=str(archive),
                    role="本机部署" if ready else "请在免费模型中修复部署",
                )
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                faults.record("models.epsilon_manifest", exc)
        return list(found.values())

    @classmethod
    def _deployed_epsilon(cls):
        items = cls._deployed_epsilons()
        return next((c for c in items if c["players"] == 4), items[0] if items else None)

    def _fallback_catalog(self) -> Dict[str, Any]:
        has_local_v3 = ((_MODELS_ROOT / "mortal" / DEFAULT_LIVE_MODEL_ID / "mortal.onnx").is_file()
                        and (_MODELS_ROOT / "mortal" / DEFAULT_LIVE_MODEL_ID / "model.json").is_file())
        models: List[Dict[str, Any]] = [
            {
                "id": DEFAULT_LIVE_MODEL_ID,
                "name": "Mortal v3 · b40c192" if has_local_v3 else "自动基线（内置规则 / 连接 :8790）",
                "family": "mortal",
                "players": 4,
                "runnable": True,
                "installed": True,
                "role": "现役基线" if has_local_v3 else "未部署神经网络时使用规则兜底",
                "version": "mortal3-b40c192",
                "purposes": ["live", "review"],
                "imported": False,
            }
        ]
        seen = set()
        if _MODELS_ROOT.is_dir():
            for child in sorted(_MODELS_ROOT.iterdir()):
                if not child.is_dir() or child.name.startswith("_"):
                    continue
                for meta_name in ("model.json", "manifest.json"):
                    mp = child / meta_name
                    if not mp.is_file():
                        continue
                    try:
                        data = json.loads(mp.read_text(encoding="utf-8"))
                        mid = str(data.get("id") or child.name).strip()
                        is_onnx = False
                        if meta_name == "model.json" and data.get("use") == "review":
                            engine = self._load_engine_file("consumer_onnx_engine", _STUDY_DIR / "onnx_engine.py")
                            is_onnx = bool((_STUDY_DIR / "mortal_local.py").is_file()
                                           and engine.review_card(mp, data))
                        if mid and mid not in seen and (is_onnx or "runnable" in data):
                            if mid == DEFAULT_LIVE_MODEL_ID:
                                if not is_onnx:
                                    continue
                                models.pop(0)
                            models.append({
                                "id": mid,
                                "name": str(data.get("name") or data.get("title") or mid),
                                "family": str(data.get("family") or "mortal"),
                                "players": int(data.get("players") or 4),
                                "runnable": is_onnx,
                                "installed": is_onnx,
                                "role": str(data.get("role") or ("本机 ONNX" if is_onnx else "")),
                                "version": str(data.get("version") or mid),
                                "purposes": list(data.get("purposes") or (["live", "review"] if is_onnx else ["file"])),
                                "imported": bool(data.get("imported", True)),
                                "runtime": {"kind": "onnx-study"} if is_onnx else {},
                            })
                            seen.add(mid)
                    except (OSError, ValueError, TypeError, AttributeError, OverflowError, ImportError, RuntimeError) as exc:
                        faults.record("models.metadata", exc)
                        continue
                    break
        return {
            "models": models,
            "active": {"live": self._active_model_id},
            "live_engine": self._active_model_id,
        }

    def _read_selection(self):
        path = _MODELS_ROOT / "active.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            if self._selection_seen:
                raise ValueError("模型选择文件已丢失")
            return {}
        if not isinstance(raw, dict) or ("live" in raw and
                (not isinstance(raw["live"], str) or not raw["live"].strip())):
            raise ValueError("模型选择文件格式异常")
        if "live" in self._roles and "live" not in raw:
            raise ValueError("模型选择文件缺少实时模型")
        self._selection_seen = True
        return raw

    def _sync_selection(self):
        try:
            roles = self._read_selection()
        except (OSError, ValueError):
            self._selection_error = "模型选择文件无法读取，未切换模型"
            return
        self._selection_error = None
        self._roles = roles
        mid = roles.get("live", DEFAULT_LIVE_MODEL_ID).strip()
        if mid != self._active_model_id:
            self._retire_pending = True
            self._active_model_id = mid
            self._reset_metrics()

    @property
    def revision(self):
        with self._lock:
            return self._revision

    @property
    def active_model_id(self) -> str:
        with self._lock:
            if self._persist_active:
                self._sync_selection()
            return self._active_model_id

    @staticmethod
    def _live_ready(card):
        return bool(card.get("installed") and card.get("runnable") and "live" in (card.get("purposes") or ()))

    def _catalog(self):
        # registry.list_all() rewrites catalog.json. Status polling must be read-only.
        with self._lock:
            mid = self.active_model_id
            issue = warning = None
            try:
                reg = self._registry_mod()
                cards = []
                for directory in reg.model_dirs():
                    try:
                        card = reg.card(directory)
                        if not isinstance(card.get("id"), str) or not card["id"].strip():
                            raise ValueError("missing model id")
                        if not isinstance(card.get("purposes"), list) or not isinstance(card.get("runtime", {}), dict):
                            raise ValueError("invalid model metadata")
                        if int(card.get("players") or 4) not in (3, 4):
                            raise ValueError("invalid player count")
                        cards.append(card)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError):
                        warning = "部分模型信息无法读取，请检查模型库"
                self._last_cards = cards
                roles = {**getattr(reg, "DEFAULT_ACTIVE", {}), **self._roles}
                purposes = getattr(reg, "PURPOSES", {})
            except (Exception, SystemExit):
                if self._last_cards:
                    cards = [dict(c, runnable=False) for c in self._last_cards]
                    issue = "模型库暂时无法读取，保留上次列表"
                elif self._is_standalone_consumer():
                    cards = self._fallback_catalog()["models"]
                    warning = "独立消费端使用内置目录和已下载的本机模型"
                else:
                    cards = []
                    issue = "模型库暂时无法读取"
                roles, purposes = self._roles, {}
            for deployed in self._deployed_epsilons():
                if not any(c["id"] == deployed["id"] and self._live_ready(c) for c in cards):
                    cards = [c for c in cards if c["id"] != deployed["id"]] + [deployed]
            if (self._is_standalone_consumer() and mid == DEFAULT_LIVE_MODEL_ID
                    and not any(c["id"] != DEFAULT_LIVE_MODEL_ID and self._live_ready(c) for c in cards)
                    and not (_MODELS_ROOT / "mortal" / DEFAULT_LIVE_MODEL_ID / "mortal.onnx").is_file()):
                warning = "当前使用内置规则兜底，建议在主程序「免费模型」下载 Mortal-S42 或部署 Epsilon-Prism"
            selected = next((c for c in cards if c["id"] == mid), None)
            if selected is None:
                selected = dict(id=mid, name=mid or "模型选择未读取", family="unknown", players=4, installed=False,
                                runnable=False, purposes=["live"])
                cards = [*cards, selected]
                issue = issue or "当前选择的模型不在模型库中"
            elif not self._live_ready(selected):
                issue = issue or "所选模型缺少运行环境、权重或实时用途"
            return dict(schema=1, root=str(_MODELS_ROOT), purposes=purposes,
                        updated_ms=int(time.time() * 1000), models=cards,
                        active={**roles, "live": mid}, live_engine=mid,
                        issue=self._selection_error or issue, warning=warning), selected

    def get_catalog(self) -> Dict[str, Any]:
        return self._catalog()[0]

    def get_active_card(self) -> Dict[str, Any]:
        return self._catalog()[1]

    def catalog_issue(self):
        return self.get_catalog()["issue"]

    @staticmethod
    def _uses_http(card):
        return ((card.get("runtime") or {}).get("kind") or "http") == "http"

    def live_snapshot(self):
        with self._lock:
            catalog, active = self._catalog()
            samples = sorted(self._samples)
            perf = dict(calls=self._calls, failures=self._failures, fallbacks=self._fallbacks,
                        discarded=self._discarded, samples=len(samples),
                        p95_ms=samples[math.ceil(.95 * len(samples)) - 1] if samples else None)
            if self._warm_result:
                perf["prewarm"] = dict(self._warm_result)
            revision, engine = self._revision, self._last_engine
            error, fallback = self._runtime_error, self._fallback_note
        options = []
        for card in catalog["models"]:
            if "live" not in (card.get("purposes") or ()) and card["id"] != active["id"]:
                continue
            options.append(dict(id=card["id"], name=card.get("name") or card["id"],
                                family=card.get("family") or "unknown", players=int(card.get("players") or 4),
                                installed=bool(card.get("installed")), runnable=self._live_ready(card),
                                role=card.get("role", ""), version=card.get("version", ""),
                                imported=bool(card.get("imported"))))
        return dict(id=active["id"], name=active.get("name") or active["id"],
                    family=active.get("family") or "unknown", players=int(active.get("players") or 4),
                    available_models=options, issue=catalog["issue"] or error, warning=catalog["warning"],
                    revision=revision, last_engine=engine, fallback=fallback, performance=perf,
                    backend="http" if self._uses_http(active) else "local",
                    model_state=("unavailable" if catalog["issue"] or error else "fallback" if fallback
                                 else "responded" if engine else "unverified"))

    def list_live_models(self) -> List[Dict[str, Any]]:
        return self.live_snapshot()["available_models"]

    def select_role(self, purpose, mid):
        if purpose not in ("review", "simulate", "baseline"):
            raise ValueError("不支持的模型用途")
        with self._selection_lock, self._lock:
            try:
                reg = self._registry_mod()
                card = reg.find(mid)
                if not card.get("installed") or purpose not in (card.get("purposes") or ()):
                    raise ValueError("模型未安装或不支持该用途")
                if self._persist_active:
                    self._read_selection()
                    reg.select(purpose, mid)
                    self._roles = self._read_selection()
                    if self._roles.get(purpose) != mid:
                        raise ValueError("模型选择未写入")
                else:
                    self._roles[purpose] = mid
                return {"active": {**self._roles, "live": self._active_model_id}}
            except (Exception, SystemExit) as exc:
                raise ValueError(f"无法选择模型 {mid}：{exc}") from exc

    @contextmanager
    def _worker_scope(self, *, switching=False):
        # Selection and evaluation can overlap. Detach idle workers only after
        # both finish, then close outside the status lock.
        with self._lock:
            if self._closed:
                raise RuntimeError("Model router is closed")
            self._worker_users += 1
        try:
            yield
        finally:
            retired = []
            with self._lock:
                self._worker_users -= 1
                self._retire_pending |= switching
                if not self._worker_users and self._retire_pending:
                    self._retire_pending = False
                    with self._worker_lock:
                        for pool in (self._epsilon_workers, self._mortal_workers):
                            for key in list(pool):
                                if key != self._active_model_id:
                                    retired.append(pool.pop(key))
            for worker in retired:
                self._close_client(worker)

    def set_live_model(self, model_id: str, *, warmup: bool = False) -> Dict[str, Any]:
        mid = str(model_id or "").strip()
        if not mid:
            raise ValueError("model_id is required")
        with self._selection_lock, self._worker_scope(switching=True):
            try:
                reg = self._registry_mod()
            except (Exception, SystemExit) as exc:
                if not self._is_standalone_consumer():
                    raise ValueError("模型库暂时无法读取") from exc
                reg = None
            try:
                deployed = next((c for c in self._deployed_epsilons() if c["id"] == mid), None)
                if deployed and self._live_ready(deployed) and not any(
                        c["id"] == mid and self._live_ready(c) for c in self._last_cards):
                    reg = None
                card = reg.find(mid) if reg else deployed or next(
                    (c for c in self._fallback_catalog()["models"] if c["id"] == mid), {})
                if not self._live_ready(card):
                    raise ValueError(f"模型 {mid} 未安装完整或不支持实时用途")
                with self._lock:
                    before = self._revision
                    old_selection = self._read_selection() if self._persist_active else None
                warmed_local = False
                if warmup:
                    if self._uses_http(card):
                        if not self._http_call("health", timeout=self._timeout_sec).ok:
                            fallback = self._find_fallback_onnx(int(card.get("players") or 4), requested=mid)
                            if not fallback or fallback["id"] != mid:
                                raise ValueError("模型服务尚未就绪，保留当前选择")
                            self._get_local_worker(fallback)
                            warmed_local = True
                    else:
                        self._get_local_worker(card)
                with self._lock:
                    if warmup and before != self._revision:
                        raise ValueError("预热期间模型配置已变化，请重新选择")
                    if self._persist_active:
                        if self._read_selection() != old_selection:
                            raise ValueError("预热期间模型选择文件已变化，保留新选择")
                        if reg:
                            reg.select("live", mid)
                        else:
                            atomic_text(_MODELS_ROOT / "active.json",
                                        json.dumps({**old_selection, "live": mid}, ensure_ascii=False))
                        if self._read_selection().get("live") != mid:
                            raise ValueError("模型选择未写入，请检查文件权限")
                    if mid != self._active_model_id or warmup:
                        self._reset_metrics()
                    if warmed_local:
                        self._warm_fallback = mid
                        self._sidecar_offline_until = time.monotonic() + 5.0
                    self._active_model_id = mid
                    self._selection_error = None
            except ValueError:
                raise
            except (Exception, SystemExit) as exc:
                raise ValueError(f"模型 {mid} 切换失败：{exc}") from exc
        return {"ok": True, "live_engine": mid, "card": card}

    def supports_players(self, num_players: int) -> bool:
        n = int(num_players or 4)
        return n in (3, 4) and any(m["players"] == n and m["runnable"] for m in self.list_live_models())

    def _resolve_model_for_players(self, num_players: int) -> tuple[Dict[str, Any], Optional[str]]:
        catalog, active_card = self._catalog()
        if not self._live_ready(active_card):
            raise ValueError(catalog["issue"] or "当前模型不可用")
        active_players = int(active_card.get("players") or 4)
        if active_players == num_players:
            return active_card, None
        cand = next((m for m in catalog["models"] if int(m.get("players") or 4) == num_players and self._live_ready(m)), None)
        if cand is not None:
            return cand, f"active={active_card.get('id')} ({active_players}P) -> auto_compat={cand.get('id')} ({num_players}P)"
        raise ValueError(f"没有可用的 {num_players} 人实时模型")

    def prewarm_async(self, num_players=None):
        """Prime the selected model worker off the event loop; never submit game events."""
        with self._lock:
            if self._closed or (self._warm_thread and self._warm_thread.is_alive()):
                return False
            self._warm_thread = threading.Thread(target=self._prewarm, args=(num_players,),
                                                 name="mortal-prewarm", daemon=True)
            self._warm_thread.start()
            return True

    def _prewarm(self, players):
        started = time.monotonic()
        revision = None
        result = {"state": "skipped"}
        try:
            with self._worker_scope():
                with self._lock:
                    selected = self.active_model_id
                    revision = self._revision
                card = self._resolve_model_for_players(players)[0] if players else self.get_active_card()
                if not self._live_ready(card) or card.get("family") not in ("mortal", "epsilon"):
                    return
                remote = self._uses_http(card)
                if remote:
                    probe = self._http_call("health")
                    if probe.ok:
                        with self._lock:
                            if revision == self._revision:
                                self._sidecar_offline_until = 0.0
                                self._warm_fallback = None
                        result["state"] = "http_ready"
                        return
                    card = self._find_fallback_onnx(players or int(card.get("players") or 4))
                    if not card:
                        result["state"] = "no_fallback"
                        return
                with self._lock:
                    if self._closed or self.active_model_id != selected or self._revision != revision:
                        return
                self._get_local_worker(card)
                with self._lock:
                    if self._closed or self.active_model_id != selected or self._revision != revision:
                        self._retire_pending = True
                        return
                    if remote and (getattr(probe, "status", "") == "unreachable" or self._is_connection_refused(RuntimeError(str(probe.error)))):
                        self._warm_fallback = card["id"]
                        self._sidecar_offline_until = time.monotonic() + 5.0
                    result.update(state="fallback_ready" if remote else "local_ready", id=card["id"])
        except Exception as exc:
            result.update(state="failed", error=type(exc).__name__)
            faults.record("models.prewarm", exc)
        finally:
            with self._lock:
                if revision == self._revision and not self._closed:
                    self._warm_result = dict(result, elapsed_ms=round((time.monotonic()-started)*1000, 1))

    def _get_local_worker(self, card: Dict[str, Any]) -> Any:
        mid = str(card["id"])
        fam = str(card.get("family") or "mortal")
        with self._worker_lock:
            if self._closed:
                raise RuntimeError("Model router is closed")
            if fam == "epsilon":
                w = self._epsilon_workers.get(mid)
                if w is None:
                    if card.get("runtime", {}).get("kind") == "epsilon-desktop":
                        mod = self._load_engine_file("consumer_epsilon", _STUDY_DIR / "epsilon_desktop.py")
                        w = mod.EpsilonLocalEngine(_MODELS_ROOT, Path(card["archive"]), model_id=mid)
                        self._epsilon_workers[mid] = w
                        return w
                    eps_mod = self._load_engine_file("riichi_models_epsilon_local", "epsilon_local.py")
                    try:
                        w = eps_mod.EpsilonLocalEngine(mid, verify=True)
                    except RuntimeError as exc:
                        if "java.dll" in str(exc).lower() or "ClassNotFoundException" in str(exc):
                            raise RuntimeError(f"{mid} 无法加载 Java 或桥接类，请检查 RIICHI_MODELS 是否指向完整模型库，路径建议使用英文。{exc}") from exc
                        raise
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
            resp = self._http_call("evaluate",
                seat=seat,
                events=events,
                at_kan_select=False,
                timeout=max(0.25, min(0.55, budget_sec)),
            )
            self._last_tenpai_ok_at = now
            return dict(resp.tenpai or {})
        except ModelChanged:
            raise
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

    def _evaluate_rule_fallback(
        self,
        *,
        seat: int,
        events: Sequence[str],
        at_kan_select: bool = False,
        num_players: int = 4,
    ) -> MortalInferenceResponse:
        from core.events.mjai import UnifiedAction
        from core.observation.adapter import ObservationAdapter
        from core.rules.shanten import calculate_shanten_34
        from core.rules.tiles import tiles_mjai_to_counts34
        from core.state_store.store import GameStateStore
        from intelligence.rule_agent.agent import RuleEngineModel

        t0 = time.perf_counter()
        store = GameStateStore(self_seat=int(seat))
        for raw_ev in events:
            try:
                obj = json.loads(raw_ev) if isinstance(raw_ev, str) else dict(raw_ev)
                store.apply_event(obj)
            except Exception:
                continue

        own_tiles = [t for t in store.hands[int(seat)] if t != "?"]
        own_counts34 = tiles_mjai_to_counts34(own_tiles)
        melds_count = len(store.melds[int(seat)])
        cur_shanten = calculate_shanten_34(own_counts34, melds_count=melds_count)
        last_ev = store.event_history[-1] if store.event_history else None
        last_type = last_ev.type if last_ev is not None else ""
        last_actor = last_ev.actor if last_ev is not None else None
        last_pai = last_ev.pai if last_ev is not None else None

        legal: List[UnifiedAction] = []
        seen_discards: set[str] = set()
        if at_kan_select or (len(own_tiles) % 3 == 2) or (last_type in ("tsumo", "chi", "pon", "reach") and last_actor == int(seat)):
            if cur_shanten < 0 and last_type == "tsumo" and last_actor == int(seat):
                legal.append(UnifiedAction(type="hora", actor=int(seat), tile=last_pai))
            for idx, tile in enumerate(own_tiles):
                if tile not in seen_discards:
                    seen_discards.add(tile)
                    legal.append(UnifiedAction(type="discard", tile=tile, actor=int(seat), raw_action_id=idx))
            if melds_count == 0 and cur_shanten <= 0 and not store.riichi_declared[int(seat)] and store.scores[int(seat)] >= 1000 and last_type != "reach":
                legal.append(UnifiedAction(type="riichi", actor=int(seat)))
        else:
            legal.append(UnifiedAction(type="pass", actor=int(seat)))
            if last_type == "dahai" and last_actor is not None and last_actor != int(seat) and last_pai and last_pai != "?":
                base_tile = {"5mr": "5m", "5pr": "5p", "5sr": "5s"}.get(last_pai, last_pai)
                matching = [t for t in own_tiles if {"5mr": "5m", "5pr": "5p", "5sr": "5s"}.get(t, t) == base_tile]
                if len(matching) >= 2:
                    legal.append(
                        UnifiedAction(
                            type="pon",
                            tile=last_pai,
                            consume_tiles=matching[:2],
                            actor=int(seat),
                            target_seat=last_actor,
                        )
                    )

        if not legal:
            legal.append(UnifiedAction(type="pass", actor=int(seat)))

        obs = ObservationAdapter().build_from_store(store, int(seat), legal, source_env="authorized")
        eval_out = RuleEngineModel().evaluate(obs)
        actions: Dict[str, Dict[str, float]] = {}
        raw_vals: List[Tuple[str, float]] = []
        for k, est in eval_out.estimates.items():
            # Map Pon/Hora cleanly into Mortal action names
            if est.action.type == "discard" and est.action.tile:
                mkey = f"discard:{est.action.tile}"
            else:
                mkey = est.action.type
            qv = float(est.q_value)
            if mkey not in actions or qv > float(actions[mkey]["q_raw"]):
                actions[mkey] = {"q_raw": round(qv, 5), "q_norm": round(qv, 4), "prob": 0.0}
                raw_vals.append((mkey, qv))
        if raw_vals:
            max_q = max(v for _, v in raw_vals)
            exps = {k: math.exp(max(-30.0, min(0.0, (v - max_q) / 0.12))) for k, v in raw_vals}
            tot = max(1e-9, sum(exps.values()))
            for k, ex in exps.items():
                actions[k]["prob"] = round(ex / tot, 5)
            best_action = max(raw_vals, key=lambda kv: kv[1])[0]
        else:
            best_action = "pass"
            actions["pass"] = {"q_raw": 0.5, "q_norm": 0.5, "prob": 1.0}

        raw_payload = {
            "engine": "consumer-rule-fallback",
            "model_id": "consumer-rule",
            "seat": int(seat),
            "event_count": len(events),
            "skipped_events": 0,
            "skipped_detail": [],
            "self_view": {"tehai34": own_counts34, "shanten": int(cur_shanten)},
            "best_action": best_action,
            "actions": actions,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "fallback_note": "Mortal offline -> consumer rule fallback",
        }
        return self._to_inference_response(
            raw_payload,
            seat=int(seat),
            events=events,
            roundtrip_ms=float(raw_payload["latency_ms"]),
        )

    def _find_fallback_onnx(self, num_players: int, *, requested=None) -> Optional[Dict[str, Any]]:
        try:
            models = self.get_catalog().get("models", [])
        except Exception:
            return None
        # The legacy HTTP package also contains a SHA-256 registered local CPU model.
        # Use the packaged encoder rather than an old private worker with host-specific paths.
        if num_players == 4 and (requested or self.active_model_id) == DEFAULT_LIVE_MODEL_ID:
            base = _MODELS_ROOT / "mortal" / DEFAULT_LIVE_MODEL_ID
            if ((base / "mortal.onnx").is_file() and (base / "model.json").is_file()
                    and (_STUDY_DIR / "mortal_local.py").is_file()):
                return dict(id=DEFAULT_LIVE_MODEL_ID, family="mortal", players=4, runtime={"kind":"onnx-study"})
        return next(
            (
                m
                for m in models
                if m.get("family") == "mortal"
                and not self._uses_http(m)
                and self._live_ready(m)
                and int(m.get("players") or 4) == int(num_players)
            ),
            None,
        )

    def _evaluate_local(self, card, seat, events, **kwargs):
        worker = self._get_local_worker(card)
        try:
            return worker.evaluate(seat, events, **kwargs)
        except (OSError, RuntimeError, EOFError):
            with self._worker_lock:
                pool = self._epsilon_workers if card.get("family") == "epsilon" else self._mortal_workers
                if pool.get(card["id"]) is worker:
                    del pool[card["id"]]
                    self._close_client(worker)
            raise

    def evaluate(self, *, seat: int, events: Sequence[str], at_kan_select=False, timeout=None) -> MortalInferenceResponse:
        start = time.perf_counter()
        with self._lock:
            selected = self.active_model_id
            revision = self._revision
        with self._evaluate_lock, self._worker_scope():
            with self._lock:
                if revision != self._revision:
                    self._discarded += 1
                    raise ModelChanged("排队期间模型配置已更新")
            response = None
            failure = None
            try:
                response = self._evaluate_once(seat=seat, events=events, at_kan_select=at_kan_select, timeout=timeout)
            except Exception as exc:
                failure = exc
            with self._lock:
                stale = self.active_model_id != selected or self._revision != revision
                if stale:
                    self._discarded += 1
                else:
                    self._calls += 1
                    self._samples.append(round((time.perf_counter() - start) * 1000, 2))
                    if response is None:
                        self._failures += 1
                        self._runtime_error = "模型推理失败，等待下一次成功响应"
                    else:
                        self._runtime_error = None
                        self._last_engine = response.engine
                        self._fallback_note = (response.raw or {}).get("fallback_note")
                        self._fallbacks += int(bool(self._fallback_note))
            if stale:
                raise ModelChanged("模型或配置已切换，旧结果已丢弃") from failure
            if failure is not None:
                raise failure
            return response

    def _evaluate_once(self, *, seat, events, at_kan_select, timeout):
        t0 = time.perf_counter()
        eff_timeout = float(timeout or self._timeout_sec)
        num_players = _infer_players_from_events(events)
        card, fallback_note = self._resolve_model_for_players(num_players)
        mid = str(card.get("id") or DEFAULT_LIVE_MODEL_ID)
        if self._uses_http(card):
            standalone = self._is_standalone_consumer()
            sidecar_cached_down = standalone and time.monotonic() < self._sidecar_offline_until
            fallback_onnx = None
            if self._warm_fallback is not None and self._sidecar_offline_until:
                fallback_onnx = self._find_fallback_onnx(num_players)
                if fallback_onnx and fallback_onnx["id"] == self._warm_fallback:
                    sidecar_cached_down = True
                    if time.monotonic() >= self._sidecar_offline_until:
                        self.prewarm_async(num_players)
            if not sidecar_cached_down:
                try:
                    resp = self._http_call("evaluate",
                        seat=seat,
                        events=events,
                        at_kan_select=at_kan_select,
                        timeout=eff_timeout,
                    )
                    self._sidecar_offline_until = 0.0
                    self._warm_fallback = None
                    if fallback_note and isinstance(resp.raw, dict):
                        resp.raw["fallback_note"] = fallback_note
                    return resp
                except ModelChanged:
                    raise
                except Exception as exc:
                    refused = self._is_connection_refused(exc)
                    if refused:
                        self._sidecar_offline_until = time.monotonic() + (30.0 if standalone else 5.0)
                    if standalone and refused:
                        _logger.info("Local HTTP :8790 sidecar unavailable; switching to local ONNX / rule fallback")
                    else:
                        _logger.warning("HTTP sidecar evaluate failed (%s), checking local ONNX fallback", exc)
                    fallback_onnx = self._find_fallback_onnx(num_players)
                    if fallback_onnx is not None:
                        raw = self._evaluate_local(fallback_onnx, seat, events, at_kan_select=at_kan_select, timeout=max(eff_timeout, 8.0))
                        if refused and fallback_onnx["id"] == DEFAULT_LIVE_MODEL_ID:
                            self._warm_fallback = fallback_onnx["id"]
                        raw["fallback_note"] = f"Mortal offline -> {fallback_onnx['id']}"
                        return self._to_inference_response(
                            raw,
                            seat=seat,
                            events=events,
                            roundtrip_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    if standalone and refused:
                        return self._evaluate_rule_fallback(
                            seat=seat,
                            events=events,
                            at_kan_select=at_kan_select,
                            num_players=num_players,
                        )
                    raise
            else:
                fallback_onnx = fallback_onnx or self._find_fallback_onnx(num_players)
                if fallback_onnx is not None:
                    raw = self._evaluate_local(fallback_onnx, seat, events, at_kan_select=at_kan_select, timeout=max(eff_timeout, 8.0))
                    raw["fallback_note"] = f"Mortal offline -> {fallback_onnx['id']}"
                    return self._to_inference_response(
                        raw,
                        seat=seat,
                        events=events,
                        roundtrip_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                return self._evaluate_rule_fallback(
                    seat=seat,
                    events=events,
                    at_kan_select=at_kan_select,
                    num_players=num_players,
                )

        eval_timeout = max(eff_timeout, 12.0 if card.get("family") == "epsilon" else 8.0)
        raw = self._evaluate_local(card, seat, events, at_kan_select=at_kan_select, timeout=eval_timeout)
        raw.setdefault("model_id", mid)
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
        if self._uses_http(card) and self._live_ready(card):
            probe_to = min(float(timeout or 0.5), 0.5) if self._is_standalone_consumer() else timeout
            h = self._http_call("health", timeout=probe_to)
            if h.ok:
                self._sidecar_offline_until = 0.0
                return h
            if self._is_standalone_consumer():
                self._sidecar_offline_until = time.monotonic() + 5.0
                fallback_onnx = self._find_fallback_onnx(4)
                if fallback_onnx is not None:
                    return MortalHealthStatus(
                        ok=True,
                        status="fallback",
                        engine=f"{fallback_onnx.get('name', fallback_onnx['id'])} (Local ONNX)",
                        strength_tier=str(fallback_onnx.get("version") or "local-onnx"),
                        mortal_onnx=True,
                        tenpai_onnx=False,
                        tenpai_tag="local_onnx",
                        onnxruntime="onnxruntime",
                        providers=["CPUExecutionProvider"],
                        intra_op_threads=4,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    )
                return MortalHealthStatus(
                    ok=True,
                    status="fallback",
                    engine="内置规则效用引擎（离线直连兜底）",
                    strength_tier="consumer-rule",
                    mortal_onnx=False,
                    tenpai_onnx=False,
                    tenpai_tag="rule_fallback",
                    onnxruntime="builtin",
                    providers=["CPU"],
                    intra_op_threads=1,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )
            return h
        with self._lock:
            ready = self._live_ready(card) and not self._runtime_error and mid == self.active_model_id
            ok = bool(ready and self._last_engine and not self._fallback_note)
        return MortalHealthStatus(
            ok=ok,
            status="ok" if ok else "unverified" if ready else "unavailable",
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
            self._closed = True
            client, self._http_client = self._http_client, None
            release = client is not None and client not in self._http_users
        if release:
            self._close_client(client)
        with self._selection_lock, self._evaluate_lock, self._worker_lock:
            workers = [*self._mortal_workers.values(), *self._epsilon_workers.values()]
            self._mortal_workers.clear()
            self._epsilon_workers.clear()
        for worker in workers:
            self._close_client(worker)
