"""找到当前用的复盘模型：软件里下载的、用途是复盘的四人模型，取最近下载的一个。"""
import json
import os
from pathlib import Path


def installed():
    out = []
    for card in Path(os.environ["MODELS_DIR"]).glob("*/model.json"):
        m = json.loads(card.read_text("utf-8"))
        path = card.parent / m["file"]
        if m.get("use") == "review" and m.get("players") == 4 and path.suffix == ".onnx" and path.is_file():
            out.append({**m, "path": path, "at": card.stat().st_mtime})
    return sorted(out, key=lambda m: -m["at"])


def current():
    return next(iter(installed()), None)


def spec(model_id):
    """mortal_local 用它取模型文件、观测版本和校验值。"""
    for m in installed():
        if m["id"] == model_id:
            return {"path": m["path"], "version": int(m.get("version") or 4) if str(m.get("version") or 4).isdigit() else 4, "name": m["title"], "sha256": m["sha256"]}
    raise ValueError("模型已经删除")
