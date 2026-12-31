"""Phase B: Mortal v3 HTTP Sidecar API Adapter.

Communicates with the isolated WSL2 Mortal v3 ONNX + libriichi sidecar
(default http://127.0.0.1:8790) over HTTP JSON.

Features:
  - Configurable base_url, api_version, health_endpoint, evaluate_endpoint
  - Single-write HTTP/1.1 keep-alive transport to avoid WSL2 wslrelay 40ms
    delayed-ACK penalty, with transparent fallback to requests.Session
  - Strict request and response schema validation
  - Bounded retries with exponential backoff on transient failures
  - Health monitoring & inference provider (CPU/GPU) telemetry
  - Per-call latency recording (avg, p50, p95, max) and structured logging
"""

from __future__ import annotations

import json
import logging
import socket
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import urlparse

import requests

try:
    from loguru import logger as _loguru_logger

    def _log_info(msg: str, **extra: Any) -> None:
        _loguru_logger.info(f"{msg} | {json.dumps(extra, ensure_ascii=False)}" if extra else msg)

    def _log_warning(msg: str, **extra: Any) -> None:
        _loguru_logger.warning(f"{msg} | {json.dumps(extra, ensure_ascii=False)}" if extra else msg)

    def _log_error(msg: str, **extra: Any) -> None:
        _loguru_logger.error(f"{msg} | {json.dumps(extra, ensure_ascii=False)}" if extra else msg)
except Exception:
    _std_logger = logging.getLogger("mortal_client")

    def _log_info(msg: str, **extra: Any) -> None:
        _std_logger.info("%s %s", msg, json.dumps(extra, ensure_ascii=False) if extra else "")

    def _log_warning(msg: str, **extra: Any) -> None:
        _std_logger.warning("%s %s", msg, json.dumps(extra, ensure_ascii=False) if extra else "")

    def _log_error(msg: str, **extra: Any) -> None:
        _std_logger.error("%s %s", msg, json.dumps(extra, ensure_ascii=False) if extra else "")


class MortalClientError(RuntimeError):
    """Base error for MortalClient failures."""


class MortalValidationError(ValueError):
    """Raised when request payload or server response fails schema validation."""


@dataclass
class MortalClientConfig:
    base_url: str = "http://127.0.0.1:8790"
    api_version: str = "3.0.0"
    health_endpoint: str = "/health"
    evaluate_endpoint: str = "/evaluate"
    timeout_sec: float = 5.0
    health_timeout_sec: float = 2.0
    max_retries: int = 2
    backoff_base_sec: float = 0.15
    backoff_max_sec: float = 1.5
    use_single_write_socket: bool = True
    latency_window: int = 500


@dataclass
class MortalHealthStatus:
    ok: bool
    status: str
    engine: str = ""
    strength_tier: str = ""
    mortal_onnx: bool = False
    tenpai_onnx: bool = False
    tenpai_tag: str = ""
    onnxruntime: str = ""
    providers: List[str] = field(default_factory=list)
    intra_op_threads: int = 0
    checked_at: float = field(default_factory=time.time)
    latency_ms: float = 0.0
    error: Optional[str] = None

    @property
    def device_mode(self) -> str:
        for p in self.providers:
            if "CUDA" in p or "Tensorrt" in p or "Dml" in p:
                return "gpu"
        return "cpu"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "engine": self.engine,
            "strength_tier": self.strength_tier,
            "mortal_onnx": self.mortal_onnx,
            "tenpai_onnx": self.tenpai_onnx,
            "tenpai_tag": self.tenpai_tag,
            "onnxruntime": self.onnxruntime,
            "providers": list(self.providers),
            "device_mode": self.device_mode,
            "intra_op_threads": self.intra_op_threads,
            "checked_at": self.checked_at,
            "latency_ms": round(self.latency_ms, 2),
            "error": self.error,
        }


@dataclass
class MortalInferenceResponse:
    engine: str
    seat: int
    event_count: int
    skipped_events: int
    skipped_detail: List[Dict[str, Any]]
    self_view: Dict[str, Any]
    best_action: str
    actions: Dict[str, Dict[str, float]]
    tenpai: Dict[str, Any]
    engine_latency_ms: float
    roundtrip_latency_ms: float
    raw: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "engine": self.engine,
            "seat": self.seat,
            "event_count": self.event_count,
            "skipped_events": self.skipped_events,
            "skipped_detail": self.skipped_detail,
            "self_view": self.self_view,
            "best_action": self.best_action,
            "actions": self.actions,
            "tenpai": self.tenpai,
            "engine_latency_ms": self.engine_latency_ms,
            "roundtrip_latency_ms": round(self.roundtrip_latency_ms, 2),
        }


class _SingleWriteHTTPClient:
    """Keep-alive HTTP/1.1 JSON client sending headers + body in one socket write.

    Avoids the 40ms delayed-ACK stall observed across Windows -> WSL2 wslrelay.exe.
    """

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._lock = threading.Lock()

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _connect(self, timeout: float) -> socket.socket:
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return sock

    def post_json(
        self, path: str, payload: Dict[str, Any], timeout: Optional[float] = None
    ) -> Tuple[int, Any]:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        head = (
            f"POST {path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: keep-alive\r\n\r\n"
        ).encode("ascii")
        to = timeout if timeout is not None else self.timeout

        with self._lock:
            for attempt in (0, 1):
                try:
                    if self._sock is None:
                        self._sock = self._connect(to)
                    self._sock.settimeout(to)
                    self._sock.sendall(head + body)
                    return self._read_response(self._sock)
                except (ConnectionRefusedError, TimeoutError):
                    self.close()
                    raise
                except (OSError, ValueError):
                    self.close()
                    if attempt == 1:
                        raise
        raise OSError("Single-write socket failed")

    @staticmethod
    def _read_response(sock: socket.socket) -> Tuple[int, Any]:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                raise ValueError("Remote closed connection before headers")
            buf += chunk
        head_bytes, _, rest = buf.partition(b"\r\n\r\n")
        lines = head_bytes.decode("latin-1").split("\r\n")
        status = int(lines[0].split()[1])
        length = 0
        is_chunked = False
        for line in lines[1:]:
            k, _, v = line.partition(":")
            kl = k.strip().lower()
            if kl == "content-length":
                length = int(v.strip())
            elif kl == "transfer-encoding" and "chunked" in v.lower():
                is_chunked = True
        if is_chunked:
            raise ValueError("Chunked transfer not handled by fast socket")
        while len(rest) < length:
            chunk = sock.recv(65536)
            if not chunk:
                raise ValueError("Remote closed connection before full body")
            rest += chunk
        raw = rest[:length].decode("utf-8") if length else ""
        return status, (json.loads(raw) if raw else None)


class MortalClient:
    """Production HTTP adapter for the Mortal v3 sidecar service."""

    def __init__(self, config: Optional[MortalClientConfig] = None) -> None:
        self.config = config or MortalClientConfig()
        self.health_validator = None
        self.base_url = self.config.base_url.rstrip("/")
        parsed = urlparse(self.base_url)
        self._host = parsed.hostname or "127.0.0.1"
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._session = requests.Session()
        self._fast_client: Optional[_SingleWriteHTTPClient] = (
            _SingleWriteHTTPClient(self._host, self._port, self.config.timeout_sec)
            if (self.config.use_single_write_socket and parsed.scheme == "http")
            else None
        )

        self._metrics_lock = threading.Lock()
        self._latencies_rt: Deque[float] = deque(maxlen=self.config.latency_window)
        self._latencies_engine: Deque[float] = deque(maxlen=self.config.latency_window)
        self._total_calls = 0
        self._error_calls = 0
        self._retry_count = 0
        self._last_health: Optional[MortalHealthStatus] = None
        self._last_error: Optional[str] = None

    def close(self) -> None:
        if self._fast_client is not None:
            self._fast_client.close()
        self._session.close()

    def __enter__(self) -> "MortalClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # ---- Request / Response Validation ----

    @staticmethod
    def normalize_events(events: Sequence[Union[str, Dict[str, Any]]]) -> List[str]:
        if not isinstance(events, (list, tuple)) or len(events) == 0:
            raise MortalValidationError("events must be a non-empty list of MJAI events")
        out: List[str] = []
        for idx, ev in enumerate(events):
            if isinstance(ev, dict):
                if "type" not in ev:
                    raise MortalValidationError(f"event[{idx}] dict missing 'type' field")
                out.append(json.dumps(ev, separators=(",", ":"), ensure_ascii=False))
            elif isinstance(ev, str):
                s = ev.strip()
                if not s:
                    raise MortalValidationError(f"event[{idx}] is empty string")
                try:
                    parsed = json.loads(s)
                except json.JSONDecodeError as exc:
                    raise MortalValidationError(f"event[{idx}] invalid JSON: {exc}") from exc
                if not isinstance(parsed, dict) or "type" not in parsed:
                    raise MortalValidationError(f"event[{idx}] JSON must be an object with 'type'")
                out.append(s)
            else:
                raise MortalValidationError(f"event[{idx}] unsupported type: {type(ev).__name__}")
        return out

    @classmethod
    def build_evaluate_payload(
        cls,
        seat: int,
        events: Sequence[Union[str, Dict[str, Any]]],
        at_kan_select: bool = False,
    ) -> Dict[str, Any]:
        if not isinstance(seat, int) or isinstance(seat, bool) or not (0 <= seat <= 3):
            raise MortalValidationError(f"seat must be int in 0..3, got {seat!r}")
        if not isinstance(at_kan_select, bool):
            raise MortalValidationError(f"at_kan_select must be bool, got {at_kan_select!r}")
        norm_events = cls.normalize_events(events)
        return {
            "seat": seat,
            "events": norm_events,
            "at_kan_select": at_kan_select,
        }

    @staticmethod
    def validate_evaluate_response(
        data: Any, roundtrip_ms: float
    ) -> MortalInferenceResponse:
        if not isinstance(data, dict):
            raise MortalValidationError(f"Expected JSON object response, got {type(data).__name__}")
        for key in ("best_action", "actions", "latency_ms"):
            if key not in data:
                raise MortalValidationError(f"Response missing required field '{key}'")
        if not isinstance(data["best_action"], str) or not data["best_action"]:
            raise MortalValidationError(f"Invalid best_action: {data['best_action']!r}")
        actions = data["actions"]
        if not isinstance(actions, dict):
            raise MortalValidationError(f"actions must be dict, got {type(actions).__name__}")
        for act_name, metrics in actions.items():
            if not isinstance(metrics, dict):
                raise MortalValidationError(f"actions[{act_name!r}] must be dict")
            for mk in ("q_raw", "q_norm", "prob"):
                if mk not in metrics or not isinstance(metrics[mk], (int, float)):
                    raise MortalValidationError(f"actions[{act_name!r}] missing numeric '{mk}'")
        tenpai = data.get("tenpai")
        if tenpai is None:
            tenpai = {}
        elif not isinstance(tenpai, dict):
            raise MortalValidationError(f"tenpai must be dict, got {type(tenpai).__name__}")

        return MortalInferenceResponse(
            engine=str(data.get("engine", "unknown")),
            seat=int(data.get("seat", 0)),
            event_count=int(data.get("event_count", 0)),
            skipped_events=int(data.get("skipped_events", 0)),
            skipped_detail=list(data.get("skipped_detail", [])),
            self_view=dict(data.get("self_view", {})),
            best_action=data["best_action"],
            actions=actions,
            tenpai=tenpai,
            engine_latency_ms=float(data["latency_ms"]),
            roundtrip_latency_ms=roundtrip_ms,
            raw=data,
        )

    # ---- Health Check ----

    def health(self, timeout: Optional[float] = None) -> MortalHealthStatus:
        url = f"{self.base_url}{self.config.health_endpoint}"
        to = timeout if timeout is not None else self.config.health_timeout_sec
        t0 = time.perf_counter()
        try:
            resp = self._session.get(url, timeout=to)
            lat_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code != 200:
                hs = MortalHealthStatus(
                    ok=False,
                    status=f"http_{resp.status_code}",
                    latency_ms=lat_ms,
                    error=resp.text[:200],
                )
            else:
                body = resp.json()
                hs = MortalHealthStatus(
                    ok=(self.health_validator(body, self._port) if self.health_validator is not None
                            else body.get("status") == "ok"),
                    status=str(body.get("status", "unknown")),
                    engine=str(body.get("engine", "")),
                    strength_tier=str(body.get("strength_tier", "")),
                    mortal_onnx=bool(body.get("mortal_onnx", False)),
                    tenpai_onnx=bool(body.get("tenpai_onnx", False)),
                    tenpai_tag=str(body.get("tenpai_tag", "")),
                    onnxruntime=str(body.get("onnxruntime", "")),
                    providers=list(body.get("providers", [])),
                    intra_op_threads=int(body.get("intra_op_threads", 0)),
                    latency_ms=lat_ms,
                )
        except Exception as exc:
            lat_ms = (time.perf_counter() - t0) * 1000.0
            hs = MortalHealthStatus(
                ok=False,
                status="unreachable",
                latency_ms=lat_ms,
                error=str(exc),
            )
        with self._metrics_lock:
            self._last_health = hs
            if not hs.ok:
                self._last_error = hs.error or hs.status
        return hs

    def is_healthy(self, max_age_sec: float = 10.0) -> bool:
        with self._metrics_lock:
            cached = self._last_health
        if cached is not None and (time.time() - cached.checked_at) <= max_age_sec:
            return cached.ok
        return self.health().ok

    # ---- Inference ----

    def evaluate(
        self,
        seat: int,
        events: Sequence[Union[str, Dict[str, Any]]],
        at_kan_select: bool = False,
        timeout: Optional[float] = None,
    ) -> MortalInferenceResponse:
        payload = self.build_evaluate_payload(seat=seat, events=events, at_kan_select=at_kan_select)
        to = timeout if timeout is not None else self.config.timeout_sec
        endpoint = self.config.evaluate_endpoint
        last_exc: Optional[Exception] = None

        for attempt in range(self.config.max_retries + 1):
            t0 = time.perf_counter()
            try:
                status_code, data = self._post_evaluate(endpoint, payload, to)
                rt_ms = (time.perf_counter() - t0) * 1000.0

                if 400 <= status_code < 500:
                    raise MortalValidationError(
                        f"Mortal API returned HTTP {status_code}: {str(data)[:250]}"
                    )
                if status_code != 200:
                    raise MortalClientError(
                        f"Mortal API returned HTTP {status_code}: {str(data)[:250]}"
                    )

                result = self.validate_evaluate_response(data, roundtrip_ms=rt_ms)
                with self._metrics_lock:
                    self._total_calls += 1
                    self._latencies_rt.append(rt_ms)
                    self._latencies_engine.append(result.engine_latency_ms)
                return result

            except MortalValidationError:
                with self._metrics_lock:
                    self._error_calls += 1
                    self._last_error = "validation_error"
                raise
            except Exception as exc:
                last_exc = exc
                with self._metrics_lock:
                    self._last_error = str(exc)
                if attempt < self.config.max_retries:
                    delay = min(
                        self.config.backoff_max_sec,
                        self.config.backoff_base_sec * (2 ** attempt),
                    )
                    with self._metrics_lock:
                        self._retry_count += 1
                    _log_warning(
                        "[MortalClient] evaluate failed, retrying",
                        attempt=attempt + 1,
                        max_retries=self.config.max_retries,
                        backoff_sec=round(delay, 3),
                        error=str(exc),
                    )
                    time.sleep(delay)
                else:
                    with self._metrics_lock:
                        self._error_calls += 1

        raise MortalClientError(
            f"Mortal evaluate failed after {self.config.max_retries + 1} attempts: {last_exc}"
        ) from last_exc

    def _post_evaluate(
        self, endpoint: str, payload: Dict[str, Any], timeout: float
    ) -> Tuple[int, Any]:
        if self._fast_client is not None:
            try:
                return self._fast_client.post_json(endpoint, payload, timeout=timeout)
            except (ConnectionRefusedError, TimeoutError):
                # Connection failures follow the caller's retry policy, not framing recovery.
                raise
            except Exception:
                # Fallback to requests.Session once if fast socket hits an unusual framing issue
                pass
        resp = self._session.post(f"{self.base_url}{endpoint}", json=payload, timeout=timeout)
        try:
            body = resp.json()
        except Exception:
            body = resp.text
        return resp.status_code, body

    # ---- Metrics ----

    def get_metrics(self) -> Dict[str, Any]:
        with self._metrics_lock:
            rt = list(self._latencies_rt)
            eng = list(self._latencies_engine)
            total = self._total_calls
            errors = self._error_calls
            retries = self._retry_count
            last_health = self._last_health.to_dict() if self._last_health else None
            last_error = self._last_error

        def _pct(vals: List[float], q: float) -> float:
            if not vals:
                return 0.0
            s = sorted(vals)
            idx = min(len(s) - 1, int(round(q * (len(s) - 1))))
            return round(s[idx], 2)

        return {
            "base_url": self.base_url,
            "evaluate_endpoint": self.config.evaluate_endpoint,
            "total_calls": total,
            "error_calls": errors,
            "retry_count": retries,
            "roundtrip_ms": {
                "avg": round(statistics.mean(rt), 2) if rt else 0.0,
                "p50": _pct(rt, 0.50),
                "p95": _pct(rt, 0.95),
                "max": round(max(rt), 2) if rt else 0.0,
            },
            "engine_ms": {
                "avg": round(statistics.mean(eng), 2) if eng else 0.0,
                "p50": _pct(eng, 0.50),
                "p95": _pct(eng, 0.95),
                "max": round(max(eng), 2) if eng else 0.0,
            },
            "last_health": last_health,
            "last_error": last_error,
        }
