"""SQLite-backed Model Registry with versioning, SHA256 verification, promotion, and rollback (P5)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = PROJECT_ROOT / "registry" / "registry.sqlite3"
DEFAULT_CATALOG_PATH = PROJECT_ROOT / "configs" / "models" / "catalog.yaml"


def sha256_file(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return "none"
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class ModelRegistry:
    """Tracks model catalog, checkpoints, hyperparams, arena metrics, and safe rollbacks."""

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._seed_catalog()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS model_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    model_code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    version TEXT NOT NULL,
                    style TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    stage TEXT NOT NULL DEFAULT 'staging',
                    artifact_path TEXT DEFAULT '',
                    sha256 TEXT DEFAULT 'none',
                    params_json TEXT DEFAULT '{}',
                    metrics_json TEXT DEFAULT '{}',
                    notes TEXT DEFAULT '',
                    created_at INTEGER NOT NULL,
                    UNIQUE(model_code, version)
                )
                """
            )
            conn.commit()

    def _seed_catalog(self) -> None:
        if not DEFAULT_CATALOG_PATH.exists():
            return
        raw = yaml.safe_load(DEFAULT_CATALOG_PATH.read_text(encoding="utf-8")) or {}
        now = int(time.time())
        with self._connect() as conn:
            for item in raw.get("models", []):
                code = item["code"]
                exists = conn.execute(
                    "SELECT 1 FROM model_versions WHERE model_code = ? LIMIT 1",
                    (code,),
                ).fetchone()
                if exists:
                    continue
                status = item.get("status", "planned")
                stage = "accepted" if status == "available" else "planned"
                conn.execute(
                    """
                    INSERT INTO model_versions
                    (model_code, name, version, style, backend, stage, artifact_path, sha256, params_json, metrics_json, notes, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        code,
                        item.get("name", code),
                        "v0.1.0",
                        item.get("style", code),
                        item.get("backend", "hybrid_fusion"),
                        stage,
                        item.get("checkpoint_hint", ""),
                        "none",
                        json.dumps({"preset": item.get("preset", "balanced")}, ensure_ascii=False),
                        json.dumps({}, ensure_ascii=False),
                        f"{item.get('objective', '')} | {item.get('method', '')}",
                        now,
                    ),
                )
            conn.commit()

    def register_version(
        self,
        model_code: str,
        name: str,
        version: str,
        style: str,
        backend: str,
        artifact_path: Optional[str | Path] = None,
        params: Optional[Dict[str, Any]] = None,
        metrics: Optional[Dict[str, Any]] = None,
        stage: str = "staging",
        notes: str = "",
    ) -> Dict[str, Any]:
        art_str = str(artifact_path) if artifact_path else ""
        digest = sha256_file(Path(art_str)) if art_str else "none"
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO model_versions
                (model_code, name, version, style, backend, stage, artifact_path, sha256, params_json, metrics_json, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    model_code,
                    name,
                    version,
                    style,
                    backend,
                    stage,
                    art_str,
                    digest,
                    json.dumps(params or {}, ensure_ascii=False),
                    json.dumps(metrics or {}, ensure_ascii=False),
                    notes,
                    now,
                ),
            )
            conn.commit()
        return self.get_version(model_code, version) or {}

    def promote(self, model_code: str, version: str, stage: str = "accepted") -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            if stage == "accepted":
                # Keep previous accepted versions marked as accepted_prev for rollback
                conn.execute(
                    "UPDATE model_versions SET stage = 'accepted_prev' WHERE model_code = ? AND stage = 'accepted'",
                    (model_code,),
                )
            conn.execute(
                "UPDATE model_versions SET stage = ? WHERE model_code = ? AND version = ?",
                (stage, model_code, version),
            )
            conn.commit()
        return self.get_version(model_code, version)

    def rollback_to_last_accepted(self, model_code: str) -> Optional[Dict[str, Any]]:
        """Roll back an abnormal active version to the previous accepted checkpoint."""
        with self._connect() as conn:
            prev = conn.execute(
                """
                SELECT version FROM model_versions
                WHERE model_code = ? AND stage = 'accepted_prev'
                ORDER BY created_at DESC LIMIT 1
                """,
                (model_code,),
            ).fetchone()
            if not prev:
                return None
            prev_ver = prev["version"]
            conn.execute(
                "UPDATE model_versions SET stage = 'rolled_back' WHERE model_code = ? AND stage = 'accepted'",
                (model_code,),
            )
            conn.execute(
                "UPDATE model_versions SET stage = 'accepted' WHERE model_code = ? AND version = ?",
                (model_code, prev_ver),
            )
            conn.commit()
        return self.get_version(model_code, prev_ver)

    def get_version(self, model_code: str, version: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM model_versions WHERE model_code = ? AND version = ?",
                (model_code, version),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def get_active(self, model_code: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM model_versions
                WHERE model_code = ? AND stage = 'accepted'
                ORDER BY created_at DESC LIMIT 1
                """,
                (model_code,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def list_models(self, model_code: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if model_code:
                rows = conn.execute(
                    "SELECT * FROM model_versions WHERE model_code = ? ORDER BY created_at DESC",
                    (model_code,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM model_versions ORDER BY model_code ASC, created_at DESC"
                ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "model_code": row["model_code"],
            "name": row["name"],
            "version": row["version"],
            "style": row["style"],
            "backend": row["backend"],
            "stage": row["stage"],
            "artifact_path": row["artifact_path"],
            "sha256": row["sha256"],
            "params": json.loads(row["params_json"] or "{}"),
            "metrics": json.loads(row["metrics_json"] or "{}"),
            "notes": row["notes"],
            "created_at": row["created_at"],
        }
