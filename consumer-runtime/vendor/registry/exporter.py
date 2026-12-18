"""Lab-to-Consumer Immutable AI Release Bundle Exporter & Loader (Model Delivery Contract).

Packages lab-trained neural checkpoints + evolved strategy profiles + calibration/arena metrics
into a self-contained, SHA256-verified directory under D:\\AImajon\\AI-RELEASES\\<release_id>\\.

This strictly separates:
  - RIICHI-LAB / RIICHI-RESEARCH-STUDIO (training, evolution, experiments, publishing)
  - RIICHI-CONSUMER-APP (lightweight inference + real-time analysis + auto-pilot play)
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from registry.registry import ModelRegistry, sha256_file

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RELEASES_ROOT = PROJECT_ROOT.parent / "AI-RELEASES"
PRESETS_YAML = PROJECT_ROOT / "configs" / "strategies" / "presets.yaml"
REPORTS_DIR = PROJECT_ROOT / "experiments" / "reports"


def export_release_bundle(
    release_id: Optional[str] = None,
    releases_root: Path = DEFAULT_RELEASES_ROOT,
    notes: str = "",
    set_as_current: bool = True,
) -> Dict[str, Any]:
    """Export all currently accepted CUDA checkpoints + evolved strategies into an immutable Release Bundle."""
    releases_root = Path(releases_root)
    releases_root.mkdir(parents=True, exist_ok=True)

    rid = release_id or time.strftime("release-%Y%m%d-%H%M%S")
    bundle_dir = releases_root / rid
    bundle_dir.mkdir(parents=True, exist_ok=True)

    reg = ModelRegistry()
    artifacts: Dict[str, Dict[str, Any]] = {}

    for code, filename in [
        ("T2_RISK", "t2_risk.pt"),
        ("M09", "m09_conditional.pt"),
        ("T4_OPPONENT", "t4_opponent_gru.pt"),
    ]:
        entry = reg.get_active(code)
        if entry and entry.get("artifact_path"):
            src = Path(entry["artifact_path"])
            if src.exists():
                dst = bundle_dir / filename
                shutil.copy2(src, dst)
                artifacts[code] = {
                    "model_code": code,
                    "version": entry["version"],
                    "backend": entry["backend"],
                    "filename": filename,
                    "sha256": sha256_file(dst),
                    "size_bytes": dst.stat().st_size,
                    "metrics": entry.get("metrics", {}),
                }

    # Assemble evolved + base strategy presets
    base_presets = {}
    if PRESETS_YAML.exists():
        base_presets = (yaml.safe_load(PRESETS_YAML.read_text(encoding="utf-8")) or {}).get("presets", {})

    evolved_path = REPORTS_DIR / "latest_evolved_strategies.json"
    evolved_summary: Dict[str, Any] = {}
    if evolved_path.exists():
        evolved_summary = json.loads(evolved_path.read_text(encoding="utf-8"))
        for persona, w_dict in evolved_summary.get("evolved_presets", {}).items():
            if persona in base_presets:
                base_presets[persona]["weights"] = w_dict
                base_presets[persona]["evolved"] = True

    strategies_file = bundle_dir / "strategies.json"
    strategies_payload = {
        "presets": base_presets,
        "evolution_summary": {
            p: {
                "evolved_avg_rank": d.get("evolved_avg_rank"),
                "evolved_fourth_rate": d.get("evolved_fourth_rate"),
                "fitness_gain": d.get("fitness_gain"),
            }
            for p, d in evolved_summary.get("details", {}).items()
        },
    }
    strategies_file.write_text(json.dumps(strategies_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    # Include frozen Mortal v3 Konten+ ONNX checksums if present
    mortal_dir = PROJECT_ROOT / "checkpoints" / "mortal"
    mortal_frozen: Dict[str, Any] = {}
    for m_fn in ("mortal.onnx", "tenpai.onnx", "grp.onnx"):
        mp = mortal_dir / m_fn
        if mp.exists():
            mortal_frozen[m_fn] = {
                "path": str(mp),
                "sha256": sha256_file(mp),
                "size_bytes": mp.stat().st_size,
            }

    manifest: Dict[str, Any] = {
        "schema_version": "1.1",
        "release_id": rid,
        "created_at": int(time.time()),
        "created_iso": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source_lab": str(PROJECT_ROOT),
        "frozen": True,
        "notes": notes or "Frozen Konten-grade Mortal v3 + CUDA neural models + practical styles",
        "artifacts": artifacts,
        "mortal_frozen_onnx": mortal_frozen,
        "strategies_file": "strategies.json",
        "strategies_sha256": sha256_file(strategies_file),
    }

    manifest_path = bundle_dir / "release_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    if set_as_current:
        current_ptr = releases_root / "current.json"
        current_ptr.write_text(
            json.dumps(
                {
                    "current_release_id": rid,
                    "updated_at": int(time.time()),
                    "manifest_path": str(manifest_path),
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    return manifest


def list_release_bundles(releases_root: Path = DEFAULT_RELEASES_ROOT) -> Dict[str, Any]:
    """List all published AI Release Bundles and verify their SHA256 integrity."""
    root = Path(releases_root)
    if not root.exists():
        return {"releases_root": str(root), "current_release_id": None, "releases": []}

    current_id = None
    cur_file = root / "current.json"
    if cur_file.exists():
        try:
            current_id = json.loads(cur_file.read_text(encoding="utf-8")).get("current_release_id")
        except Exception:
            pass

    releases: List[Dict[str, Any]] = []
    for sub in sorted(root.iterdir(), reverse=True):
        if not sub.is_dir():
            continue
        mf = sub / "release_manifest.json"
        if not mf.exists():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            ok = verify_release_bundle(sub)
            data["verified"] = ok["valid"]
            data["bundle_dir"] = str(sub)
            data["is_current"] = (data.get("release_id") == current_id)
            releases.append(data)
        except Exception:
            pass

    return {
        "releases_root": str(root),
        "current_release_id": current_id,
        "releases": releases,
    }


def verify_release_bundle(bundle_dir: str | Path) -> Dict[str, Any]:
    """Verify SHA256 checksums of every artifact in an AI Release Bundle before consumer loading."""
    bdir = Path(bundle_dir)
    mf = bdir / "release_manifest.json"
    if not mf.exists():
        return {"valid": False, "errors": ["missing release_manifest.json"]}

    manifest = json.loads(mf.read_text(encoding="utf-8"))
    errors: List[str] = []

    strat_p = bdir / manifest.get("strategies_file", "strategies.json")
    if not strat_p.exists():
        errors.append("missing strategies.json")
    elif sha256_file(strat_p) != manifest.get("strategies_sha256"):
        errors.append("checksum mismatch on strategies.json")

    for code, art in manifest.get("artifacts", {}).items():
        fp = bdir / art["filename"]
        if not fp.exists():
            errors.append(f"missing artifact {code}: {art['filename']}")
        elif sha256_file(fp) != art["sha256"]:
            errors.append(f"checksum mismatch on {code}: {art['filename']}")

    return {"valid": len(errors) == 0, "errors": errors, "manifest": manifest}


def set_current_release(release_id: str, releases_root: Path = DEFAULT_RELEASES_ROOT) -> Dict[str, Any]:
    """Point current.json to another verified Release Bundle (for instant upgrade or rollback)."""
    root = Path(releases_root)
    bdir = root / release_id
    check = verify_release_bundle(bdir)
    if not check["valid"]:
        raise ValueError(f"Release {release_id} failed verification: {check['errors']}")
    cur_file = root / "current.json"
    payload = {
        "current_release_id": release_id,
        "updated_at": int(time.time()),
        "manifest_path": str(bdir / "release_manifest.json"),
    }
    cur_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload
