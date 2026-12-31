"""本机离线 Mortal 引擎：给牌谱复盘用，接口与 Mortal 8790 sidecar 的 POST /evaluate 返回结构相同。

支持的模型（RIICHI-MODELS 里登记的 id）：
  mortal-s42        PyTorch 权重 + Mortal v4 网络定义（发布包 runtime/mortal）
  mortal-s42-onnx   同一份权重的 ONNX 导出，onnxruntime CPU

观测编码统一用本机编译的 libriichi v4（mortal-s42/release/runtime/mortal/libriichi*.pyd）。
只做离线逐巡评估：输入是已经结束的对局事件，不连接任何对局。

用法：
  from mortal_local import LocalEngine
  eng = LocalEngine("mortal-s42-onnx")
  res = eng.evaluate(seat, events)            # events: mjai 事件字符串列表，截至决策点
命令行：
  python mortal_local.py check --model mortal-s42-onnx      载入并跑一个合成局面
  python mortal_local.py serve --model mortal-s42           stdin 每行 {"seat":..,"events":[..]}，stdout 每行结果
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

ROOT = Path(os.environ.get("RIICHI_MODELS", Path(__file__).resolve().parents[1]))
S42 = ROOT / "mortal" / "mortal-s42" / "release"
S42_ONNX = ROOT / "mortal" / "mortal-s42-onnx" / "release" / "model.onnx"
RUNTIME = S42 / "runtime" / "mortal"

TILE34 = (
    "1m", "2m", "3m", "4m", "5m", "6m", "7m", "8m", "9m",
    "1p", "2p", "3p", "4p", "5p", "6p", "7p", "8p", "9p",
    "1s", "2s", "3s", "4s", "5s", "6s", "7s", "8s", "9s",
    "E", "S", "W", "N", "P", "F", "C",
)
# 与 8790 sidecar 的 ACTION46_NAMES 完全相同，复盘按这些名字比对
ACTION46 = tuple(f"discard:{t}" for t in TILE34) + (
    "discard:5mr", "discard:5pr", "discard:5sr", "riichi", "chi_low", "chi_mid", "chi_high",
    "pon", "kan", "hora", "ryukyoku", "pass",
)
MODELS = {
    "mortal-s42": {"tag": "mortal4-s42-8k (PyTorch)", "kind": "torch"},
    "mortal-s42-onnx": {"tag": "mortal4-s42-8k (ONNX)", "kind": "onnx"},
}


def _libriichi():
    if str(RUNTIME) not in sys.path:
        sys.path.insert(0, str(RUNTIME))
    import libriichi  # noqa: E402  本机编译的 v4 编码器

    return libriichi


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class LocalEngine:
    def __init__(self, model_id: str, threads: int = 4, verify: bool = True):
        self.model_id = model_id
        self.version = 4
        onnx_path, onnx_sha = S42_ONNX, None
        if model_id in MODELS and not (ROOT / model_id / "model.json").is_file():
            self.tag = MODELS[model_id]["tag"]
            self.kind = MODELS[model_id]["kind"]
        else:  # 手动导入的 Mortal 系 ONNX（runtime.kind = onnx-mortal）
            if str(Path(__file__).resolve().parent) not in sys.path:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
            from onnx_engine import spec

            try:
                sp = spec(model_id)
            except (ValueError, SystemExit) as e:
                raise ValueError(f"本机引擎不支持 {model_id}：{e}")
            self.tag, self.kind, self.version = f"{model_id} (ONNX v{sp['version']})", "onnx", sp["version"]
            onnx_path, onnx_sha = sp["path"], sp["sha256"]
        self.riichi = _libriichi()
        t0 = time.perf_counter()
        if self.kind == "onnx" and onnx_sha is not None:
            import onnxruntime as ort

            if verify and _sha256(onnx_path) != onnx_sha:
                raise ValueError(f"{onnx_path.name} 的 sha256 与登记值不一致")
            so = ort.SessionOptions()
            so.intra_op_num_threads = threads
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self.sess = ort.InferenceSession(str(onnx_path), sess_options=so, providers=["CPUExecutionProvider"])
        elif self.kind == "onnx":
            import onnxruntime as ort

            card = json.loads((S42_ONNX.parents[1] / "model.json").read_text(encoding="utf-8"))
            if verify and _sha256(S42_ONNX) != card["files"][0]["sha256"]:
                raise ValueError("model.onnx 的 sha256 与登记值不一致")
            so = ort.SessionOptions()
            so.intra_op_num_threads = threads
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self.sess = ort.InferenceSession(str(S42_ONNX), sess_options=so, providers=["CPUExecutionProvider"])
        else:
            import torch

            torch.set_num_threads(threads)
            if str(S42) not in sys.path:
                sys.path.insert(0, str(S42))
            from inference import load_engine  # 发布包自带的加载器，会核对 sha256

            self.engine = load_engine("cpu")
        self.load_ms = round((time.perf_counter() - t0) * 1000)
        self._ps = None
        self._seat: Optional[int] = None
        self._fed: List[str] = []
        self._skipped: List[Dict[str, Any]] = []

    # ------------------------------------------------------------ 状态
    def _state(self, seat: int, events: List[str]):
        """事件是上一次的延长时只补喂新事件；否则重建。"""
        n = len(self._fed)
        if self._ps is None or seat != self._seat or len(events) < n or events[:n] != self._fed:
            self._ps = self.riichi.state.PlayerState(seat)
            self._seat, self._fed, self._skipped = seat, [], []
            n = 0
        for i, ev in enumerate(events[n:], start=n):
            try:
                self._ps.update(ev)
            except Exception as exc:  # 记下来，不吞掉漂移
                if len(self._skipped) < 8:
                    self._skipped.append({"index": i, "event": ev[:160], "error": str(exc)[:160]})
                else:
                    self._skipped.append({"index": i})
            self._fed.append(ev)
        return self._ps

    def _q(self, obs: np.ndarray, mask: np.ndarray) -> np.ndarray:
        if self.kind == "onnx":
            return self.sess.run(None, {"obs": obs[None], "mask": mask[None]})[0][0]
        _, q, _, _ = self.engine.react_batch([obs], [mask], None)
        return np.asarray(q[0], dtype=np.float32)

    # ------------------------------------------------------------ 评估
    def evaluate(self, seat: int, events: List[str], at_kan_select: bool = False) -> Dict[str, Any]:
        t0 = time.perf_counter()
        ps = self._state(seat, events)
        obs, mask = ps.encode_obs(self.version, at_kan_select)
        obs = np.asarray(obs, dtype=np.float32)
        mask = np.asarray(mask, dtype=np.bool_)
        q_raw = self._q(obs, mask)

        legal_q = np.where(mask, q_raw, -1e9)
        shifted = (legal_q - np.max(legal_q)) / 0.12  # 与 8790 相同的温度，概率可直接对比
        exp_q = np.where(mask, np.exp(np.clip(shifted, -40.0, 0.0)), 0.0)
        probs = exp_q / max(1e-9, float(exp_q.sum()))
        legal_vals = q_raw[mask]
        if len(legal_vals) >= 2:
            q_min, span = float(np.min(legal_vals)), max(1e-5, float(np.max(legal_vals) - np.min(legal_vals)))
        elif len(legal_vals) == 1:
            q_min, span = float(legal_vals[0]) - 1.0, 1.0
        else:
            q_min, span = 0.0, 1.0
        actions: Dict[str, Dict[str, float]] = {}
        for idx in range(46):
            if not mask[idx]:
                continue
            q_v = float(q_raw[idx])
            actions[ACTION46[idx]] = {
                "q_raw": round(q_v, 5),
                "q_norm": round(min(0.99, max(0.15, 0.18 + 0.80 * ((q_v - q_min) / span))), 4),
                "prob": round(float(probs[idx]), 5),
            }
        best_idx = int(np.argmax(legal_q)) if mask.any() else 45
        try:
            self_view = {"tehai34": [int(x) for x in ps.tehai], "akas_in_hand": [bool(x) for x in ps.akas_in_hand],
                         "shanten": int(ps.shanten)}
        except Exception:
            self_view = {}
        return {
            "engine": self.tag,
            "model_id": self.model_id,
            "seat": seat,
            "event_count": len(events),
            "skipped_events": len(self._skipped),
            "skipped_detail": self._skipped[:8],
            "self_view": self_view,
            "best_action": ACTION46[best_idx],
            "actions": actions,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


def _check(model_id: str) -> Dict[str, Any]:
    eng = LocalEngine(model_id)
    hand = ["2m", "3m", "4m", "5p", "6p", "7p", "2s", "3s", "4s", "7s", "8s", "E", "E"]
    tehais = [["?"] * 13 for _ in range(4)]
    tehais[0] = hand
    evs = [
        {"type": "start_game", "names": ["p0", "p1", "p2", "p3"]},
        {"type": "start_kyoku", "bakaze": "E", "dora_marker": "1m", "kyoku": 1, "honba": 0, "kyotaku": 0, "oya": 0,
         "scores": [25000] * 4, "tehais": tehais},
        {"type": "tsumo", "actor": 0, "pai": "1p"},
    ]
    res = eng.evaluate(0, [json.dumps(e) for e in evs])
    top = sorted(res["actions"].items(), key=lambda kv: -kv[1]["q_raw"])[:3]
    return {"model": model_id, "engine": res["engine"], "load_ms": eng.load_ms, "latency_ms": res["latency_ms"],
            "legal": len(res["actions"]), "best": res["best_action"], "top3": top, "shanten": res["self_view"].get("shanten")}


def main(argv: Optional[List[str]] = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="mortal_local")
    ap.add_argument("op", choices=["check", "serve"])
    ap.add_argument("--model", default="mortal-s42-onnx")
    a = ap.parse_args(argv)
    if a.op == "check":
        print(json.dumps(_check(a.model), ensure_ascii=False))
        return 0
    eng = LocalEngine(a.model)
    print(json.dumps({"ready": True, "engine": eng.tag, "load_ms": eng.load_ms}), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            out = eng.evaluate(int(req["seat"]), list(req["events"]), bool(req.get("at_kan_select", False)))
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
