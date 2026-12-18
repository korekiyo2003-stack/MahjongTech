"""Verified AI Release Bundle Loader for RIICHI-CONSUMER-APP.

Strictly consumes ONLY immutable, SHA256-verified AI Release Bundles exported by the Lab
into D:\\AImajon\\AI-RELEASES\\<release_id>\\. Never accesses training code or lab DBs.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class LoadedRelease:
    release_id: str
    bundle_dir: Path
    manifest: Dict[str, Any]
    strategies: Dict[str, Any]
    risk_checkpoint: Optional[Path]
    conditional_checkpoint: Optional[Path]
    verified: bool


class ConsumerReleaseLoader:
    """Discovers, SHA256-verifies, and hot-loads Lab-published AI Release Bundles."""

    def __init__(self, releases_root: str | Path) -> None:
        self.releases_root = Path(releases_root)

    def get_current_release_id(self) -> Optional[str]:
        cur = self.releases_root / "current.json"
        if not cur.exists():
            return None
        try:
            return json.loads(cur.read_text(encoding="utf-8")).get("current_release_id")
        except Exception:
            return None

    def list_available(self) -> List[Dict[str, Any]]:
        if not self.releases_root.exists():
            return []
        cur_id = self.get_current_release_id()
        out: List[Dict[str, Any]] = []
        for sub in sorted(self.releases_root.iterdir(), reverse=True):
            mf = sub / "release_manifest.json"
            if not sub.is_dir() or not mf.exists():
                continue
            try:
                data = json.loads(mf.read_text(encoding="utf-8"))
                ok, errs = self._verify_dir(sub, data)
                out.append(
                    {
                        "release_id": data.get("release_id", sub.name),
                        "created_iso": data.get("created_iso", ""),
                        "notes": data.get("notes", ""),
                        "artifacts": list((data.get("artifacts") or {}).keys()),
                        "verified": ok,
                        "errors": errs,
                        "is_lab_current": data.get("release_id") == cur_id,
                    }
                )
            except Exception:
                pass
        return out

    def _verify_dir(self, bdir: Path, manifest: Dict[str, Any]) -> tuple[bool, List[str]]:
        errs: List[str] = []
        sf = bdir / manifest.get("strategies_file", "strategies.json")
        if not sf.exists():
            errs.append("missing strategies.json")
        elif _sha256(sf) != manifest.get("strategies_sha256"):
            errs.append("checksum mismatch on strategies.json")
        for code, art in (manifest.get("artifacts") or {}).items():
            fp = bdir / art["filename"]
            if not fp.exists():
                errs.append(f"missing {code}")
            elif _sha256(fp) != art["sha256"]:
                errs.append(f"checksum mismatch on {code}")
        return len(errs) == 0, errs

    def load_release(self, release_id: Optional[str] = None) -> Optional[LoadedRelease]:
        rid = release_id or self.get_current_release_id()
        if not rid:
            avail = self.list_available()
            if not avail:
                return None
            rid = avail[0]["release_id"]

        bdir = self.releases_root / rid
        mf_path = bdir / "release_manifest.json"
        if not mf_path.exists():
            return None
        manifest = json.loads(mf_path.read_text(encoding="utf-8"))
        ok, errs = self._verify_dir(bdir, manifest)
        if not ok:
            raise ValueError(f"AI Release Bundle '{rid}' integrity check failed: {errs}")

        strat_path = bdir / manifest.get("strategies_file", "strategies.json")
        strategies = json.loads(strat_path.read_text(encoding="utf-8"))
        arts = manifest.get("artifacts") or {}
        risk_p = (bdir / arts["T2_RISK"]["filename"]) if "T2_RISK" in arts else None
        cond_p = (bdir / arts["M09"]["filename"]) if "M09" in arts else None

        return LoadedRelease(
            release_id=rid,
            bundle_dir=bdir,
            manifest=manifest,
            strategies=strategies,
            risk_checkpoint=risk_p,
            conditional_checkpoint=cond_p,
            verified=True,
        )
