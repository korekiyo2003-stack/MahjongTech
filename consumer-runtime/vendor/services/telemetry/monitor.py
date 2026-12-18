"""Hardware Telemetry (CPU/RAM/NVIDIA GPU/CUDA) & SQLite Decision Trace Logger."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List

import psutil

try:
    import torch
except ImportError:  # pragma: no cover
    torch = None

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TELEMETRY_DB = PROJECT_ROOT / "experiments" / "telemetry.sqlite3"


class TelemetryService:
    """Monitors CPU/GPU/CUDA health, rolling inference latency, and logs decisions to SQLite."""

    def __init__(self, db_path: Path = DEFAULT_TELEMETRY_DB) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._latencies: Deque[float] = deque(maxlen=200)
        self._gpu_cache: Dict[str, Any] = {}
        self._gpu_cache_ts: float = 0.0
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS decision_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_ms INTEGER NOT NULL,
                    game_id TEXT NOT NULL,
                    seat INTEGER NOT NULL,
                    state_version INTEGER NOT NULL,
                    mode TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    strategy_preset TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    action_tile TEXT,
                    final_score REAL,
                    latency_ms REAL NOT NULL,
                    valid INTEGER NOT NULL,
                    payload_json TEXT
                )
                """
            )
            conn.commit()

    def record_decision(self, decision_dict: Dict[str, Any]) -> None:
        diag = decision_dict.get("diagnostics", {})
        rec = decision_dict.get("recommended_action", {})
        cands = decision_dict.get("candidates", [])
        top_score = float(cands[0]["final_score"]) if cands else 0.0
        latency = float(diag.get("latency_ms", 0.0))
        self._latencies.append(latency)

        try:
            with sqlite3.connect(str(self.db_path)) as conn:
                conn.execute(
                    """
                    INSERT INTO decision_logs
                    (ts_ms, game_id, seat, state_version, mode, model_id, strategy_preset,
                     action_type, action_tile, final_score, latency_ms, valid, payload_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(time.time() * 1000),
                        str(decision_dict.get("game_id", "")),
                        int(decision_dict.get("seat", 0)),
                        int(decision_dict.get("state_version", 0)),
                        str(decision_dict.get("mode", "advisor")),
                        str(diag.get("model_id", "M01")),
                        str(diag.get("strategy_preset", "balanced")),
                        str(rec.get("type", "pass")),
                        rec.get("tile"),
                        top_score,
                        latency,
                        1 if diag.get("valid", True) else 0,
                        json.dumps(diag, ensure_ascii=False),
                    ),
                )
                conn.commit()
        except Exception:
            pass

    def _query_gpu(self) -> Dict[str, Any]:
        now = time.time()
        if now - self._gpu_cache_ts < 3.0 and self._gpu_cache:
            return self._gpu_cache
        info: Dict[str, Any] = {
            "available": False,
            "cuda_ready": bool(torch is not None and torch.cuda.is_available()),
            "name": "CPU",
            "util_pct": 0.0,
            "mem_used_mb": 0.0,
            "mem_total_mb": 0.0,
            "temp_c": 0.0,
        }
        try:
            res = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
                if len(parts) >= 5:
                    info.update(
                        {
                            "available": True,
                            "name": parts[0],
                            "util_pct": float(parts[1]),
                            "mem_used_mb": float(parts[2]),
                            "mem_total_mb": float(parts[3]),
                            "temp_c": float(parts[4]),
                        }
                    )
        except Exception:
            pass
        self._gpu_cache = info
        self._gpu_cache_ts = now
        return info

    def snapshot(self) -> Dict[str, Any]:
        lats = list(self._latencies)
        avg_lat = round(sum(lats) / len(lats), 2) if lats else 0.0
        p95_lat = round(sorted(lats)[int(0.95 * (len(lats) - 1))], 2) if lats else 0.0
        mem = psutil.virtual_memory()
        return {
            "cpu_pct": round(psutil.cpu_percent(interval=None), 1),
            "ram_used_gb": round(mem.used / (1024 ** 3), 2),
            "ram_total_gb": round(mem.total / (1024 ** 3), 2),
            "ram_pct": round(mem.percent, 1),
            "gpu": self._query_gpu(),
            "inference_latency_avg_ms": avg_lat,
            "inference_latency_p95_ms": p95_lat,
            "decisions_logged": len(lats),
            "timestamp_ms": int(time.time() * 1000),
        }

    def recent_decision_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        try:
            with sqlite3.connect(str(self.db_path)) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT * FROM decision_logs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []
