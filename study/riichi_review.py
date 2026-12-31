"""riichi_review — 牌谱复盘（离线）。

读一局已经结束的 MJAI 牌谱（Consumer 对局结束时写到 RIICHI-LAB\\datasets\\replays 的 .jsonl），
在自己座位的每个决策点，把截至该点的事件交给复盘引擎，拿到推荐和每个合法动作的 Q 值，和实际的选择对比。
不连对局、不碰 8780。

复盘引擎由 RIICHI-MODELS\\active.json 的 review 决定（控制台「策略库」里切换），也可以用 --engine 指定：
    mortal-v3-b40c192   本机 Mortal sidecar（8790 POST /evaluate，现有接口），默认
    mortal-s42 / mortal-s42-onnx   RIICHI-MODELS 里的 Mortal v4 权重，本进程内离线推理，不需要 8790
不同引擎的结果分开缓存（非默认引擎的缓存文件名带引擎 id）。

    riichi_review.py list
    riichi_review.py analyze FILE [--seat N] [--force]

analyze 每行输出一个 JSON：
    {"type": "progress", "done": 12, "total": 180}
    {"type": "result", "review": {...}}       结果同时缓存到 riichi-app\\data\\reviews\\
    {"type": "error", "message": "..."}
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

_DATA_HOME = Path(os.environ.get("MAHJONGTECH_HOME") or (Path(os.environ.get("LOCALAPPDATA", ".")) / "MahjongTech" / "Consumer"))
REPLAYS_DIR = Path(os.environ.get("REPLAYS_DIR") or os.environ.get("RIICHI_REPLAYS_DIR") or (_DATA_HOME / "replays"))
APP_ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = Path(os.environ.get("STUDY_DATA") or (_DATA_HOME / "study")) / "reviews"
IMPORT_DIR = CACHE_DIR / "imported"
MORTAL = "http://127.0.0.1:8790"
MODELS_ROOT = Path(os.environ.get("MODELS_DIR") or os.environ.get("RIICHI_MODELS") or (_DATA_HOME / "models"))
DEFAULT_ENGINE = "mortal-v3-b40c192"
LOCAL_ENGINES = ("mortal-s42", "mortal-s42-onnx")
REVIEW_VERSION = 2
TOP_N = 8

TILE34 = (
    "1m", "2m", "3m", "4m", "5m", "6m", "7m", "8m", "9m",
    "1p", "2p", "3p", "4p", "5p", "6p", "7p", "8p", "9p",
    "1s", "2s", "3s", "4s", "5s", "6s", "7s", "8s", "9s",
    "E", "S", "W", "N", "P", "F", "C",
)
T_INDEX = {t: i for i, t in enumerate(TILE34)}
WIND_CN = {"E": "东", "S": "南", "W": "西", "N": "北"}
SUBFOLDER_LABEL = {"": "正式对局", "test": "测试实例", "accept": "验收实例", "probe": "探测实例", "imported": "导入"}


def emit(**evt: Any) -> None:
    sys.stdout.write(json.dumps(evt, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def base_tile(t: str) -> str:
    return t[:-1] if t.endswith("r") else t


# ---------------------------------------------------------------- 向听数（一般形 / 七对 / 国士）
def shanten(counts: Tuple[int, ...]) -> int:
    return _shanten(tuple(counts))


@lru_cache(maxsize=20000)
def _shanten(c: Tuple[int, ...]) -> int:
    total = sum(c)
    need = total // 3
    best = _regular(list(c), need)
    if total == 13:
        pairs = sum(1 for x in c if x >= 2)
        kinds = sum(1 for x in c if x >= 1)
        best = min(best, 6 - pairs + max(0, 7 - kinds))
        yao = [0, 8, 9, 17, 18, 26] + list(range(27, 34))
        k = sum(1 for i in yao if c[i] >= 1)
        best = min(best, 13 - k - (1 if any(c[i] >= 2 for i in yao) else 0))
    return best


def _regular(c: List[int], need: int) -> int:
    best = 99

    def dfs(i: int, m: int, t: int, p: int) -> None:
        nonlocal best
        while i < 34 and c[i] == 0:
            i += 1
        if i == 34:
            tt = min(t, need - m)
            best = min(best, 2 * (need - m) - tt - p)
            return
        suited = i < 27
        r = i % 9
        if c[i] >= 3:
            c[i] -= 3; dfs(i, m + 1, t, p); c[i] += 3
        if suited and r <= 6 and c[i + 1] and c[i + 2]:
            c[i] -= 1; c[i + 1] -= 1; c[i + 2] -= 1
            dfs(i, m + 1, t, p)
            c[i] += 1; c[i + 1] += 1; c[i + 2] += 1
        if c[i] >= 2:
            c[i] -= 2
            if p == 0:
                dfs(i, m, t, 1)
            dfs(i, m, t + 1, p)
            c[i] += 2
        if suited and r <= 7 and c[i + 1]:
            c[i] -= 1; c[i + 1] -= 1; dfs(i, m, t + 1, p); c[i] += 1; c[i + 1] += 1
        if suited and r <= 6 and c[i + 2]:
            c[i] -= 1; c[i + 2] -= 1; dfs(i, m, t + 1, p); c[i] += 1; c[i + 2] += 1
        c[i] -= 1; dfs(i + 1, m, t, p); c[i] += 1

    dfs(0, 0, 0, 0)
    return best


# ---------------------------------------------------------------- 动作对照
def actual_name(ev: Dict[str, Any]) -> str:
    t = ev.get("type")
    if t == "dahai":
        return f"discard:{ev['pai']}"
    if t == "reach":
        return "riichi"
    if t == "pon":
        return "pon"
    if t in ("ankan", "kakan", "daiminkan"):
        return "kan"
    if t == "hora":
        return "hora"
    if t == "ryukyoku":
        return "ryukyoku"
    if t == "chi":
        pai = T_INDEX.get(base_tile(ev["pai"]), 0)
        cons = sorted(T_INDEX.get(base_tile(x), 0) for x in ev.get("consumed", []))
        if cons and pai < cons[0]:
            return "chi_low"
        if cons and pai > cons[-1]:
            return "chi_high"
        return "chi_mid"
    return "pass"


def same_action(a: str, b: str) -> bool:
    """赤五和普通五当作同一手"""
    if a.startswith("discard:") and b.startswith("discard:"):
        return base_tile(a[8:]) == base_tile(b[8:])
    return a == b


def action_label(a: str) -> str:
    if a.startswith("discard:"):
        return f"打 {a[8:]}"
    return {
        "riichi": "立直", "pon": "碰", "kan": "杠", "hora": "和了", "ryukyoku": "九种九牌流局",
        "chi_low": "吃（低位）", "chi_mid": "吃（嵌张）", "chi_high": "吃（高位）", "pass": "不鸣（跳过）",
    }.get(a, a)


def hand_tiles(tehai34: List[int], akas: List[bool]) -> List[str]:
    out: List[str] = []
    red_idx = {4: 0, 13: 1, 22: 2}
    for i, n in enumerate(tehai34):
        for k in range(n):
            if i in red_idx and k == 0 and akas and akas[red_idx[i]]:
                out.append(TILE34[i] + "r")
            else:
                out.append(TILE34[i])
    return out


def hand_shanten(tehai34: List[int]) -> Optional[int]:
    """决策点的向听数。摸牌后（3n+2 张）= 打掉一张后能达到的最小向听。
    不用 Mortal 返回的 shanten：那是摸牌前 13 张的值，会比实际晚一巡。"""
    total = sum(tehai34)
    if total == 0:
        return None
    if total % 3 == 2:
        if _regular(list(tehai34), total // 3) == -1 or (total == 14 and sum(1 for x in tehai34 if x == 2) == 7):
            return -1  # 已经和了形
        return min(shanten(tuple(tehai34[:i] + [tehai34[i] - 1] + tehai34[i + 1:])) for i in range(34) if tehai34[i])
    return shanten(tuple(tehai34))


def shanten_after_discard(tehai34: List[int], action: str) -> Optional[int]:
    if not action.startswith("discard:"):
        return None
    i = T_INDEX.get(base_tile(action[8:]))
    if i is None or tehai34[i] <= 0:
        return None
    c = list(tehai34)
    c[i] -= 1
    return shanten(tuple(c))


# ---------------------------------------------------------------- 牌谱
def load_events(path: Path) -> List[str]:
    text = path.read_text(encoding="utf-8-sig")
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) == 1 and lines[0].startswith("["):
        return [json.dumps(e, ensure_ascii=False) for e in json.loads(lines[0])]
    return lines


def kyoku_label(ev: Dict[str, Any]) -> str:
    return f"{WIND_CN.get(ev.get('bakaze', 'E'), ev.get('bakaze'))}{ev.get('kyoku', 1)}局 {ev.get('honba', 0)}本场"


def decision_points(events: List[Dict[str, Any]], seat: int) -> List[Dict[str, Any]]:
    """自己的回合（摸牌后 / 立直宣言后 / 鸣牌后）和别人打出的牌（能不能鸣、荣和）"""
    pts: List[Dict[str, Any]] = []
    label, junme = "", 0
    for i, ev in enumerate(events):
        t = ev.get("type")
        if t == "start_kyoku":
            label, junme = kyoku_label(ev), 0
            continue
        actor = ev.get("actor")
        if actor == seat and t in ("tsumo", "reach", "pon", "chi"):
            if t == "tsumo":
                junme += 1
            nxt = next((e for e in events[i + 1:] if e.get("actor") == seat), None)
            if nxt is None or nxt.get("type") == "reach_accepted":
                continue
            pts.append({"idx": i, "kind": "turn", "kyoku": label, "junme": junme, "trigger": t,
                        "draw": ev.get("pai") if t == "tsumo" else None, "actual": actual_name(nxt)})
        elif t == "dahai" and actor is not None and actor != seat:
            act = "pass"
            for e in events[i + 1:]:
                et = e.get("type")
                if et in ("tsumo", "dahai", "end_kyoku", "ryukyoku", "start_kyoku"):
                    break
                if e.get("actor") == seat and et in ("chi", "pon", "daiminkan", "hora"):
                    act = actual_name(e)
                    break
            pts.append({"idx": i, "kind": "call", "kyoku": label, "junme": junme, "trigger": t,
                        "from": actor, "discard": ev.get("pai"), "actual": act})
    return pts


def kyoku_results(events: List[Dict[str, Any]], seat: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for ev in events:
        t = ev.get("type")
        if t == "start_kyoku":
            cur = {"kyoku": kyoku_label(ev), "oya": ev.get("oya"), "delta": 0, "result": ""}
            out.append(cur)
        elif cur and t == "reach_accepted" and ev.get("actor") == seat:
            cur["delta"] -= 1000
        elif cur and t == "hora":
            d = (ev.get("deltas") or [0, 0, 0, 0])[seat]
            cur["delta"] += d
            who = "自己" if ev.get("actor") == seat else f"{ev.get('actor')} 家"
            how = "自摸" if ev.get("actor") == ev.get("target") else "荣和"
            cur["result"] = (cur["result"] + "；" if cur["result"] else "") + f"{who}{how}"
        elif cur and t == "ryukyoku":
            d = (ev.get("deltas") or [0, 0, 0, 0])[seat]
            cur["delta"] += d
            cur["result"] = "流局"
    return out


# ---------------------------------------------------------------- 分析
def review_engine() -> str:
    """策略库里选的复盘引擎；读不到就用默认的 8790"""
    try:
        e = json.loads((MODELS_ROOT / "active.json").read_text(encoding="utf-8")).get("review")
    except Exception:
        e = None
    if e in LOCAL_ENGINES:
        return e
    if e and e != DEFAULT_ENGINE:  # 策略库里手动导入的 Mortal 系 ONNX 也走本机引擎
        try:
            card = json.loads((MODELS_ROOT / "mortal" / e / "model.json").read_text(encoding="utf-8"))
            if (card.get("runtime") or {}).get("kind") == "onnx-mortal":
                return e
        except Exception:
            pass
    return DEFAULT_ENGINE


def _suffix(engine: str) -> str:
    return "" if engine == DEFAULT_ENGINE else f".{engine}"


def cache_path(path: Path, seat: int, engine: str = DEFAULT_ENGINE) -> Path:
    h = hashlib.sha1(str(path.resolve()).lower().encode()).hexdigest()[:8]
    return CACHE_DIR / f"{path.stem}.{h}.seat{seat}{_suffix(engine)}.json"


_local_engines: Dict[str, Any] = {}


def local_engine(engine: str):
    if engine not in _local_engines:
        eng_dir = MODELS_ROOT / "_engines"
        if str(eng_dir) not in sys.path:
            sys.path.insert(0, str(eng_dir))
        from mortal_local import LocalEngine

        _local_engines[engine] = LocalEngine(engine)
    return _local_engines[engine]


def mortal_ok() -> Optional[str]:
    try:
        r = requests.get(f"{MORTAL}/health", timeout=4)
        v = r.json()
        return v.get("engine") if v.get("status") == "ok" else None
    except Exception:
        return None


def analyze(path: Path, seat: int, force: bool, engine_id: Optional[str] = None) -> Dict[str, Any]:
    engine_id = engine_id or review_engine()
    cp = cache_path(path, seat, engine_id)
    st = path.stat()
    if cp.exists() and not force:
        try:
            cached = json.loads(cp.read_text(encoding="utf-8"))
            if cached.get("version") == REVIEW_VERSION and cached.get("file_mtime") == int(st.st_mtime):
                cached["from_cache"] = True
                return cached
        except Exception:
            pass

    if engine_id == DEFAULT_ENGINE:
        engine = mortal_ok()
        if not engine:
            raise RuntimeError("Mortal（8790）没在运行。复盘要用本机 Mortal 逐巡分析：先在「服务」里启动 Mortal 再试；"
                               "或在「策略库」把复盘引擎切到 Mortal-S42（本机离线，不需要 8790）。")
        local = None
    else:
        try:
            local = local_engine(engine_id)
        except Exception as e:
            raise RuntimeError(f"载入复盘引擎 {engine_id} 失败：{e}")
        engine = local.tag

    raw = load_events(path)
    events = [json.loads(l) for l in raw]
    pts = decision_points(events, seat)
    total = len(pts)
    emit(type="progress", done=0, total=total)
    sess = requests.Session()
    decisions: List[Dict[str, Any]] = []
    t0 = time.time()
    for n, p in enumerate(pts, 1):
        if local is not None:
            res = local.evaluate(seat, raw[: p["idx"] + 1])
        else:
            r = sess.post(f"{MORTAL}/evaluate", json={"seat": seat, "events": raw[: p["idx"] + 1]}, timeout=30)
            r.raise_for_status()
            res = r.json()
        actions: Dict[str, Dict[str, float]] = res.get("actions") or {}
        if n % 8 == 0 or n == total:
            emit(type="progress", done=n, total=total)
        if len(actions) <= 1:
            continue  # 只有一种合法动作（例如立直后摸切），不算决策
        best = res.get("best_action") or max(actions, key=lambda a: actions[a]["q_raw"])
        actual = p["actual"]
        a_info = actions.get(actual)
        if a_info is None and actual.startswith("discard:"):
            # 赤五：牌谱打的是 5m，Mortal 只给了 5mr（或反过来）
            alt = next((k for k in actions if same_action(k, actual)), None)
            a_info = actions.get(alt) if alt else None
        sv = res.get("self_view") or {}
        tehai34 = sv.get("tehai34") or [0] * 34
        top = sorted(actions.items(), key=lambda kv: -kv[1]["q_raw"])[:4]
        dec = {
            **{k: v for k, v in p.items() if k != "idx"},
            "event_index": p["idx"],
            "hand": hand_tiles(tehai34, sv.get("akas_in_hand") or []),
            "shanten": hand_shanten(tehai34),
            "best": best,
            "best_label": action_label(best),
            "actual_label": action_label(actual),
            "match": same_action(best, actual),
            "best_prob": actions[best]["prob"],
            "actual_prob": a_info["prob"] if a_info else None,
            "q_loss": round(actions[best]["q_raw"] - a_info["q_raw"], 4) if a_info else None,
            "shanten_after_actual": shanten_after_discard(tehai34, actual),
            "shanten_after_best": shanten_after_discard(tehai34, best),
            "top": [{"action": k, "label": action_label(k), "prob": v["prob"], "q": v["q_raw"]} for k, v in top],
            "skipped_events": res.get("skipped_events", 0),
        }
        if dec["match"]:
            dec["q_loss"] = 0.0
        decisions.append(dec)

    for i, d in enumerate(decisions):
        d["id"] = i
    misses = [d for d in decisions if not d["match"] and d["q_loss"] is not None]
    worst = sorted(misses, key=lambda d: -d["q_loss"])[:TOP_N]
    matched = sum(1 for d in decisions if d["match"])
    review = {
        "version": REVIEW_VERSION,
        "file": str(path),
        "file_name": path.name,
        "file_mtime": int(st.st_mtime),
        "seat": seat,
        "engine": engine,
        "engine_id": engine_id,
        "analyzed_ms": int(time.time() * 1000),
        "elapsed_ms": int((time.time() - t0) * 1000),
        "event_count": len(events),
        "kyokus": kyoku_results(events, seat),
        "summary": {
            "decisions": len(decisions),
            "matched": matched,
            "match_rate": round(matched / len(decisions), 4) if decisions else None,
            "turn_decisions": sum(1 for d in decisions if d["kind"] == "turn"),
            "call_decisions": sum(1 for d in decisions if d["kind"] == "call"),
            "total_q_loss": round(sum(d["q_loss"] for d in misses), 3),
            "drift_events": sum(d["skipped_events"] for d in decisions[-1:]),
        },
        "worst": [d["id"] for d in worst],
        "decisions": decisions,
        "from_cache": False,
    }
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")
    return review


# ---------------------------------------------------------------- 列表
def list_replays() -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    roots = [(REPLAYS_DIR, "")] + [(d, d.name) for d in sorted(REPLAYS_DIR.iterdir()) if d.is_dir()] if REPLAYS_DIR.exists() else []
    roots.append((IMPORT_DIR, "imported"))
    eng = review_engine()
    sfx = _suffix(eng)
    for folder, tag in roots:
        if not folder.exists():
            continue
        for p in folder.iterdir():
            if not p.is_file() or p.suffix.lower() not in (".jsonl", ".json"):
                continue
            st = p.stat()
            pat = re.compile(re.escape(p.stem) + r"\.[0-9a-f]{8}\.seat(\d)" + re.escape(sfx) + r"\.json$")
            cached = sorted(int(m.group(1)) for c in CACHE_DIR.glob(f"{p.stem}.*.json")
                            if (m := pat.match(c.name))) if CACHE_DIR.exists() else []
            items.append({"path": str(p), "name": p.name, "folder": tag, "folder_label": SUBFOLDER_LABEL.get(tag, tag),
                          "size": st.st_size, "mtime_ms": int(st.st_mtime * 1000), "reviewed_seats": cached})
    items.sort(key=lambda x: -x["mtime_ms"])
    return {"replays_dir": str(REPLAYS_DIR), "items": items, "mortal": mortal_ok(), "engine_id": eng,
            "engine_local": eng != DEFAULT_ENGINE}


# ---------------------------------------------------------------- 战术统计（只读牌谱，不用 Mortal）
def game_stats(events: List[Dict[str, Any]], seat: int) -> Dict[str, Any]:
    """一局牌谱里指定座位的战术指标原始计数"""
    g = {"kyoku": 0, "win": 0, "tsumo": 0, "ron": 0, "dealin": 0, "riichi": 0, "riichi_win": 0, "call_kyoku": 0,
         "call_win": 0, "draw": 0, "draw_tenpai": 0, "draw_known": 0, "win_points": 0, "dealin_points": 0,
         "win_junme": 0, "oya_kyoku": 0, "oya_win": 0, "final_score": None, "rank": None}
    scores: Optional[List[int]] = None
    reached = called = dealt_in = False
    junme = 0
    for ev in events:
        t = ev.get("type")
        if t == "start_kyoku":
            g["kyoku"] += 1
            scores = list(ev.get("scores") or [25000] * 4)
            reached = called = dealt_in = False
            junme = 0
            if ev.get("oya") == seat:
                g["oya_kyoku"] += 1
            g["_oya"] = ev.get("oya")
        elif t == "tsumo" and ev.get("actor") == seat:
            junme += 1
        elif t == "reach_accepted" and ev.get("actor") == seat:
            reached = True
            g["riichi"] += 1
            if scores:
                scores[seat] -= 1000
        elif t == "reach_accepted" and scores and ev.get("actor") is not None:
            scores[ev["actor"]] -= 1000
        elif t in ("pon", "chi", "daiminkan") and ev.get("actor") == seat and not called:
            called = True
            g["call_kyoku"] += 1
        elif t == "hora":
            d = list(ev.get("deltas") or [0, 0, 0, 0])
            if scores:
                # deltas 已含供托；立直棒在宣言时扣过，这里只加 deltas
                scores = [s + x for s, x in zip(scores, d)]
            if ev.get("actor") == seat:
                g["win"] += 1
                g["tsumo" if ev.get("target") == seat else "ron"] += 1
                g["win_points"] += max(0, d[seat])
                g["win_junme"] += junme
                g["riichi_win"] += 1 if reached else 0
                g["call_win"] += 1 if called else 0
                g["oya_win"] += 1 if g.get("_oya") == seat else 0
            elif ev.get("target") == seat:
                # A single discard may pay several winners in the same hand.
                if not dealt_in:
                    g["dealin"] += 1
                    dealt_in = True
                g["dealin_points"] += -min(0, d[seat])
        elif t == "ryukyoku":
            d = list(ev.get("deltas") or [0, 0, 0, 0])
            if scores:
                scores = [s + x for s, x in zip(scores, d)]
            g["draw"] += 1
            if any(d):
                g["draw_known"] += 1
                g["draw_tenpai"] += 1 if d[seat] > 0 else 0
    g.pop("_oya", None)
    if scores:
        g["final_score"] = scores[seat]
        # 同分按起家顺序（座位号小的在前）
        g["rank"] = 1 + sum(1 for i, s in enumerate(scores) if s > scores[seat] or (s == scores[seat] and i < seat))
    return g


STAT_KEYS = ["kyoku", "win", "tsumo", "ron", "dealin", "riichi", "riichi_win", "call_kyoku", "call_win", "draw",
             "draw_tenpai", "draw_known", "win_points", "dealin_points", "win_junme", "oya_kyoku", "oya_win"]


def tactical_stats(seat: int, folder: Optional[str]) -> Dict[str, Any]:
    games: List[Dict[str, Any]] = []
    for it in list_replays()["items"]:
        if folder is not None and it["folder"] != folder:
            continue
        # Legacy live feeds lack the complete settlement data of an official replay.
        name = it["name"].lower()
        if name.startswith("live_match_") and name.endswith(".jsonl"):
            continue
        try:
            evs = [json.loads(line) for line in load_events(Path(it["path"]))]
            if not all(isinstance(e, dict) and isinstance(e.get("type"), str) for e in evs):
                continue
            if not any(e["type"] == "start_kyoku" for e in evs):
                continue
            for ev in evs:
                for field in ("seat", "actor", "target", "oya"):
                    if field in ev and (type(ev[field]) is not int or not 0 <= ev[field] < 4):
                        raise ValueError("Invalid replay seat")
                for field in ("scores", "deltas"):
                    values = ev.get(field)
                    if values is not None and (not isinstance(values, list) or len(values) not in (3, 4)
                                               or not all(type(v) is int for v in values)):
                        raise ValueError("Invalid replay scores")
            g = game_stats(evs, seat)
            g.update(name=it["name"], path=it["path"], folder=it["folder"], mtime_ms=it["mtime_ms"],
                     complete=any(e["type"] == "end_game" for e in evs))
        except (OSError, ValueError, TypeError, LookupError, ArithmeticError, RecursionError):
            continue
        games.append(g)
    tot = {k: sum(g[k] for g in games) for k in STAT_KEYS}
    ranks = [g["rank"] for g in games if g["rank"] and g["complete"]]
    tot["games"] = len(games)
    tot["ranked_games"] = len(ranks)
    tot["rank_dist"] = [ranks.count(r) for r in (1, 2, 3, 4)]
    return {"seat": seat, "folder": folder, "games": games, "total": tot}


# ---------------------------------------------------------------- 策略分析（汇总已缓存的 Mortal 复盘）
def strategy_stats(seat: int) -> Dict[str, Any]:
    def bucket():
        return {"n": 0, "match": 0, "q": 0.0}

    def add(b, d):
        b["n"] += 1
        b["match"] += 1 if d["match"] else 0
        b["q"] += d.get("q_loss") or 0.0

    total, top3 = bucket(), 0
    cats = {k: bucket() for k in ("discard", "riichi", "call", "hora")}
    shan = {k: bucket() for k in ("0", "1", "2", "3+")}
    stage = {k: bucket() for k in ("1-6", "7-12", "13+")}
    tend = {"riichi_over": 0, "riichi_under": 0, "call_over": 0, "call_under": 0, "hora_miss": 0}
    hist = [0, 0, 0, 0, 0]
    edges = [0.02, 0.05, 0.1, 0.2]
    games: List[Dict[str, Any]] = []
    calls = ("chi", "pon", "kan", "daiminkan")
    eng = review_engine()
    pattern = f"*.seat{seat}{_suffix(eng)}.json"
    for cp in sorted(CACHE_DIR.glob(pattern)) if CACHE_DIR.exists() else []:
        try:
            rv = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if rv.get("version") != REVIEW_VERSION or rv.get("seat") != seat:
            continue
        ds = rv.get("decisions") or []
        gb = bucket()
        for d in ds:
            add(total, d)
            add(gb, d)
            acts = [t["action"] for t in d.get("top") or []]
            if any(same_action(d["actual"], a) for a in acts[:3]):
                top3 += 1
            a, b = d["actual"], d["best"]
            names = set(acts) | {a, b}
            if "hora" in names:
                add(cats["hora"], d)
                if b == "hora" and a != "hora":
                    tend["hora_miss"] += 1
            elif d["kind"] == "call":
                add(cats["call"], d)
                a_call, b_call = a.split("_")[0] in calls, b.split("_")[0] in calls
                tend["call_over"] += 1 if a_call and not b_call else 0
                tend["call_under"] += 1 if b_call and not a_call else 0
            elif "riichi" in names:
                add(cats["riichi"], d)
                tend["riichi_over"] += 1 if a == "riichi" and b != "riichi" else 0
                tend["riichi_under"] += 1 if b == "riichi" and a != "riichi" else 0
            else:
                add(cats["discard"], d)
            if d["kind"] == "turn" and d.get("shanten") is not None and d["shanten"] >= 0:
                add(shan[str(d["shanten"]) if d["shanten"] < 3 else "3+"], d)
            j = d.get("junme") or 0
            add(stage["1-6" if j <= 6 else "7-12" if j <= 12 else "13+"], d)
            if not d["match"]:
                q = d.get("q_loss") or 0.0
                hist[sum(1 for e in edges if q >= e)] += 1
        src = Path(rv.get("file", cp.name))
        games.append({"name": src.name, "decisions": gb["n"], "match": gb["match"], "q": round(gb["q"], 4),
                      "mtime_ms": int(rv.get("file_mtime", 0)) * 1000})
    games.sort(key=lambda g: g["mtime_ms"])
    return {"seat": seat, "games": games, "total": total, "top3": top3, "categories": cats, "shanten": shan,
            "stage": stage, "tendency": tend, "q_hist": hist, "q_edges": edges,
            "engine": mortal_ok() if eng == DEFAULT_ENGINE else eng, "engine_id": eng}


def main(argv: Optional[List[str]] = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="riichi_review")
    ap.add_argument("op", choices=["list", "analyze", "stats", "strategy"])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--seat", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--folder", default=None, help="stats：只统计这个子目录（空串 = 正式对局）")
    ap.add_argument("--engine", default=None, help="analyze：指定复盘引擎 id（默认按策略库的选择）")
    a = ap.parse_args(argv)
    if a.op == "list":
        print(json.dumps(list_replays(), ensure_ascii=False))
        return 0
    if a.op == "stats":
        print(json.dumps(tactical_stats(max(0, min(3, a.seat)), a.folder), ensure_ascii=False))
        return 0
    if a.op == "strategy":
        print(json.dumps(strategy_stats(max(0, min(3, a.seat))), ensure_ascii=False))
        return 0
    if not a.file:
        ap.error("analyze 需要牌谱文件")
    try:
        review = analyze(Path(a.file), max(0, min(3, a.seat)), a.force, a.engine)
        emit(type="result", review=review)
        return 0
    except Exception as e:
        emit(type="error", message=f"{e}" if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
