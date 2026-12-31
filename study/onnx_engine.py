"""找到当前用的复盘模型：软件里下载的、用途是复盘的四人模型，取最近下载的一个。"""
import json
import os
import re
from pathlib import Path


def review_card(card, m):
    """复盘和实时建议共用一份模型文件检查。载入时由 LocalEngine 校验 SHA-256。"""
    if not isinstance(m, dict) or m.get("use") != "review" or m.get("players") != 4:
        return None
    name = m.get("file")
    if not isinstance(name, str) or Path(name).name != name or not name.lower().endswith(".onnx"):
        return None
    path = card.parent / name
    if (m.get("id") != card.parent.name or not path.is_file()
            or path.resolve().parent != card.parent.resolve()
            or not re.fullmatch(r"[0-9a-fA-F]{64}", str(m.get("sha256", "")))):
        return None
    size = path.stat().st_size
    if not size or size != m.get("bytes", size):
        return None
    return {**m, "path": path, "title": m.get("title") or m["id"],
            "sha256": m["sha256"].lower(), "at": card.stat().st_mtime}


def installed():
    out = []
    for card in Path(os.environ["MODELS_DIR"]).glob("*/model.json"):
        try:
            item = review_card(card, json.loads(card.read_text("utf-8-sig")))
            if item:
                out.append(item)
        except (OSError, ValueError, RuntimeError):
            continue
    return sorted(out, key=lambda m: -m["at"])


def current():
    return next(iter(installed()), None)


def spec(model_id):
    """mortal_local 用它取模型文件、观测版本和校验值。"""
    if model_id == "mortal-v3-b40c192":
        root = Path(os.environ["MODELS_DIR"]).resolve()
        base = root / "mortal" / model_id
        card, model = base / "model.json", base / "mortal.onnx"
        if card.is_file() and model.is_file():
            meta = json.loads(card.read_text("utf-8-sig"))
            digest = next((f.get("sha256") for f in meta.get("files", [])
                           if isinstance(f, dict) and f.get("path") == model.name), None)
            if (base.resolve() != base or card.resolve() != card or model.resolve() != model
                    or meta.get("id") != model_id or meta.get("players") != 4
                    or "live" not in meta.get("purposes", []) or meta.get("family") != "mortal"
                    or not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest)):
                raise ValueError("Invalid local Mortal v3 manifest")
            return dict(path=model, version=3, name=model_id, sha256=digest.lower())
    for m in installed():
        if m["id"] == model_id:
            return {"path": m["path"], "version": int(m.get("version") or 4) if str(m.get("version") or 4).isdigit() else 4, "name": m["title"], "sha256": m["sha256"]}
    raise ValueError("模型已经删除")
