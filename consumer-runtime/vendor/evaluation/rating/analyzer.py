"""Replay & River Rating Analyzer (MAKA / Mortal-Style Match Audit).

Supports:
  - Standard MJAI `.jsonl` replays (local simulator, Tenhou, Akagi logs)
  - Mahjong Soul (`MjSoulReplay`) JSON replays via `riichienv.MjSoulReplay`

Outputs:
  - Overall Playing Rating (0–100) & Rank Tier (魂天级 S+ / 雀圣级 S / 雀豪级 A / 雀杰级 B / 初心 C)
  - Top-1 AI Agreement Rate & Top-3 Reasonable Rate & Avg Score Loss per Decision
  - River / Playstyle Telemetry (Riichi rate, Call rate, Win rate, Deal-in rate, Avg Win/Loss pts)
  - Ranked Bad Moves (恶手清单) with side-by-side actual vs benchmark recommendation & Coach lesson!
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import riichienv

from control.strategy_router.router import StrategyRouter
from core.coach.explainer import generate_coaching_lesson
from core.events.mjai import MjaiEvent, parse_mjai_event
from core.rules.tiles import mjai_to_zh
from environments.replay.env import ReplayEnvironment


def rating_to_tier(rating: float) -> Dict[str, str]:
    if rating >= 91.0:
        return {"grade": "S+", "tier_zh": "魂天级", "comment": "决策极度精准，几乎无明显失误，攻守与牌效均达顶级水准"}
    if rating >= 84.0:
        return {"grade": "S", "tier_zh": "雀圣级", "comment": "整体牌理扎实，仅在少数边缘攻防或副露判断上有微小分差"}
    if rating >= 75.0:
        return {"grade": "A", "tier_zh": "雀豪级", "comment": "牌效与基础防守良好，需重点复盘下方恶手清单中的立直与弃和抉择"}
    if rating >= 65.0:
        return {"grade": "B", "tier_zh": "雀杰级", "comment": "存在若干进张损失或无谓放铳，建议开启「新手入门教学流」系统训练牌理"}
    return {"grade": "C", "tier_zh": "初心级", "comment": "孤张处理与防守意识有较大提升空间，优先巩固五搭子与立直现物防守"}


def _format_act_zh(act_type: str, tile: Optional[str]) -> str:
    m = {
        "discard": "打 ",
        "riichi": "立直",
        "chi": "吃 ",
        "pon": "碰 ",
        "ankan": "暗杠 ",
        "kakan": "加杠 ",
        "daiminkan": "大明杠 ",
        "ron": "荣和 ",
        "tsumo": "自摸 ",
        "pass": "跳过",
    }
    return (m.get(act_type, act_type) + (mjai_to_zh(tile) if tile else "")).strip()


def load_replay_events_auto(path: str | Path) -> List[MjaiEvent]:
    """Load either MJAI JSONL or Mahjong Soul JSON replay into unified MjaiEvent list."""
    p = Path(path)
    text = p.read_text(encoding="utf-8").strip()
    if not text:
        return []

    # Try Mahjong Soul JSON replay first when file looks like a single JSON object
    if text.startswith("{") and "\n" not in text[:200] or text.endswith("}") and not text.startswith('{"type"'):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and "type" not in obj:
                ms = riichienv.MjSoulReplay.from_dict(obj)
                events: List[MjaiEvent] = [parse_mjai_event({"type": "start_game"})]
                for kyoku in ms.take_kyokus():
                    for ev in getattr(kyoku, "events", []):
                        events.append(parse_mjai_event(ev))
                events.append(parse_mjai_event({"type": "end_game"}))
                return events
        except Exception:
            pass

    events = []
    for line in text.splitlines():
        line = line.strip()
        if line:
            events.append(parse_mjai_event(line))
    return events


def analyze_river_stats(events: List[MjaiEvent], seat: int) -> Dict[str, Any]:
    """Extract river & playstyle statistics for a seat from MJAI events."""
    rounds = 0
    riichis = 0
    calls = 0
    wins = 0
    deal_ins = 0
    win_pts: List[int] = []
    deal_in_loss: List[int] = []
    discards = 0
    tsumogiri = 0
    call_rounds = set()
    cur_round = 0

    for ev in events:
        if ev.type == "start_kyoku":
            rounds += 1
            cur_round = rounds
        elif ev.type == "reach_accepted" and ev.actor == seat:
            riichis += 1
        elif ev.type in ("chi", "pon", "daiminkan") and ev.actor == seat:
            call_rounds.add(cur_round)
        elif ev.type == "dahai" and ev.actor == seat:
            discards += 1
            if ev.tsumogiri:
                tsumogiri += 1
        elif ev.type == "hora":
            deltas = ev.deltas or [0, 0, 0, 0]
            if ev.actor == seat:
                wins += 1
                if seat < len(deltas) and deltas[seat] > 0:
                    win_pts.append(int(deltas[seat]))
            elif ev.target == seat:
                deal_ins += 1
                if seat < len(deltas) and deltas[seat] < 0:
                    deal_in_loss.append(int(-deltas[seat]))

    calls = len(call_rounds)
    r = max(1, rounds)
    return {
        "rounds": rounds,
        "discards": discards,
        "tsumogiri_rate": round(tsumogiri / max(1, discards), 4),
        "riichi_rate": round(riichis / r, 4),
        "call_rate": round(calls / r, 4),
        "win_rate": round(wins / r, 4),
        "deal_in_rate": round(deal_ins / r, 4),
        "avg_win_points": round(sum(win_pts) / len(win_pts), 1) if win_pts else 0.0,
        "avg_deal_in_loss": round(sum(deal_in_loss) / len(deal_in_loss), 1) if deal_in_loss else 0.0,
    }


def analyze_replay_rating(
    path: str | Path,
    perspective_seat: int = 0,
    router: Optional[StrategyRouter] = None,
    max_decisions: int = 160,
    top_blunders: int = 8,
) -> Dict[str, Any]:
    """Run full MAKA/Mortal-style decision rating & bad-move audit on a finished replay."""
    t0 = time.perf_counter()
    events = load_replay_events_auto(path)
    if not events:
        raise ValueError(f"Empty or unreadable replay: {path}")

    replay = ReplayEnvironment(
        events=events,
        game_id=Path(path).stem,
        perspective_seat=perspective_seat,
        allow_oracle=False,
    )
    eval_router = router or StrategyRouter(auto_load_registry=True)
    river_stats = analyze_river_stats(events, perspective_seat)
    raw_event_lines = [ev.to_jsonl() for ev in events]
    mortal_model = eval_router.models.get("mortal")
    use_mortal_ref = bool(
        mortal_model is not None and hasattr(mortal_model, "probe_sidecar") and mortal_model.probe_sidecar(force=True)
    )

    total_checked = 0
    mortal_live_hits = 0
    top1_hits = 0
    top3_hits = 0
    losses: List[float] = []
    blunders: List[Dict[str, Any]] = []
    timeline: List[Dict[str, Any]] = []

    limit = min(replay.total_decisions, max_decisions)
    for idx in range(limit):
        frame = replay.get_frame(idx)
        if frame is None:
            continue
        obs = frame.observation
        if len(obs.legal_actions) <= 1:
            continue

        ev_prefix = raw_event_lines[: frame.event_index] if use_mortal_ref else None
        dec = eval_router.decide(
            obs,
            mode="replay_lab",
            override_model="mortal" if use_mortal_ref else None,
            event_history=ev_prefix,
            prefer_mortal_backbone=use_mortal_ref,
        )
        if "mortal_v3" in str(dec.diagnostics.model_backend):
            mortal_live_hits += 1
        cands = dec.candidates
        if not cands:
            continue

        top_score = cands[0].final_score
        actual = frame.actual_action

        # Find actual action in ranked candidates
        actual_rank = len(cands)
        actual_score = cands[-1].final_score
        for r_idx, c in enumerate(cands):
            if c.action.type == actual.type and (c.action.tile == actual.tile or actual.tile is None):
                actual_rank = r_idx + 1
                actual_score = c.final_score
                break

        loss = max(0.0, top_score - actual_score)
        total_checked += 1
        losses.append(loss)
        if actual_rank == 1 or loss <= 0.5:
            top1_hits += 1
        if actual_rank <= 3 or loss <= 4.0:
            top3_hits += 1

        timeline.append(
            {
                "step_index": frame.step_index,
                "round": f"{obs.public_table.round_wind}{obs.public_table.kyoku}局 第{obs.public_table.turn}巡",
                "turn": obs.public_table.turn,
                "shanten": obs.own_hand.shanten,
                "hand": list(obs.own_hand.tiles),
                "actual_type": actual.type,
                "actual_tile": actual.tile,
                "actual_action": _format_act_zh(actual.type, actual.tile),
                "actual_rank": actual_rank,
                "actual_score": round(actual_score, 2),
                "ai_best_type": cands[0].action.type,
                "ai_best_tile": cands[0].action.tile,
                "ai_best_action": _format_act_zh(cands[0].action.type, cands[0].action.tile),
                "ai_best_score": round(top_score, 2),
                "score_loss": round(loss, 2),
                "model_backend": dec.diagnostics.model_backend,
                "tenpai_probs": dict(dec.risk_view.get("tenpai_probs", {})),
            }
        )
        if loss >= 4.0:
            coach = generate_coaching_lesson(obs, cands)
            blunders.append(
                {
                    "step_index": frame.step_index,
                    "round": f"{obs.public_table.round_wind}{obs.public_table.kyoku}局 第{obs.public_table.turn}巡",
                    "shanten": obs.own_hand.shanten,
                    "hand": list(obs.own_hand.tiles),
                    "actual_action": _format_act_zh(actual.type, actual.tile),
                    "actual_score": round(actual_score, 2),
                    "ai_best_action": _format_act_zh(cands[0].action.type, cands[0].action.tile),
                    "ai_best_score": round(top_score, 2),
                    "score_loss": round(loss, 2),
                    "severity": "重大恶手" if loss >= 14.0 else ("明显失误" if loss >= 8.0 else "轻微疑问手"),
                    "coach_headline": coach["headline"],
                    "coach_reason": coach["why_best"],
                    "coach_concept": coach["key_concept"],
                }
            )

    blunders.sort(key=lambda b: b["score_loss"], reverse=True)
    avg_loss = sum(losses) / max(1, len(losses))
    top1_rate = top1_hits / max(1, total_checked)
    top3_rate = top3_hits / max(1, total_checked)

    # Composite Rating (0–100) weighted by Top-1/Top-3 agreement & low EV loss
    raw_rating = 100.0 - avg_loss * 2.1 - (1.0 - top1_rate) * 18.0 - (1.0 - top3_rate) * 20.0
    rating = round(min(99.5, max(35.0, raw_rating)), 1)
    tier = rating_to_tier(rating)

    # Compute final seat rank
    final_scores = replay.final_scores()
    ordered = sorted(range(4), key=lambda s: (-final_scores[s], s))
    final_rank = ordered.index(perspective_seat) + 1

    return {
        "filename": Path(path).name,
        "seat": perspective_seat,
        "final_scores": final_scores,
        "final_rank": final_rank,
        "rating": rating,
        "grade": tier["grade"],
        "tier_zh": tier["tier_zh"],
        "tier_comment": tier["comment"],
        "benchmark_engine": (
            "Mortal v3 魂天+ (mortal3-b40c192)"
            if mortal_live_hits > 0
            else eval_router.active_model_code
        ),
        "mortal_live_decisions": mortal_live_hits,
        "decisions_evaluated": total_checked,
        "top1_agreement": round(top1_rate, 4),
        "top3_agreement": round(top3_rate, 4),
        "avg_score_loss": round(avg_loss, 2),
        "blunder_count": len(blunders),
        "river_stats": river_stats,
        "top_blunders": blunders[:top_blunders],
        "timeline": timeline,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
    }


def analyze_replay_batch(
    paths: List[str | Path],
    perspective_seat: int = 0,
    router: Optional[StrategyRouter] = None,
    max_decisions_per_game: int = 60,
) -> Dict[str, Any]:
    """Aggregate multi-match Rating trend & personal river profile across finished replays."""
    t0 = time.perf_counter()
    eval_router = router or StrategyRouter(auto_load_registry=True)
    games: List[Dict[str, Any]] = []
    for p in paths:
        try:
            rep = analyze_replay_rating(
                p,
                perspective_seat=perspective_seat,
                router=eval_router,
                max_decisions=max_decisions_per_game,
                top_blunders=3,
            )
            games.append(rep)
        except Exception:
            continue

    if not games:
        raise ValueError("No valid replay files could be analyzed in batch.")

    n = len(games)
    avg_rating = round(sum(g["rating"] for g in games) / n, 1)
    tier = rating_to_tier(avg_rating)
    avg_rank = round(sum(g["final_rank"] for g in games) / n, 2)
    avg_top1 = round(sum(g["top1_agreement"] for g in games) / n, 4)
    avg_win = round(sum(g["river_stats"]["win_rate"] for g in games) / n, 4)
    avg_deal_in = round(sum(g["river_stats"]["deal_in_rate"] for g in games) / n, 4)
    avg_riichi = round(sum(g["river_stats"]["riichi_rate"] for g in games) / n, 4)
    avg_call = round(sum(g["river_stats"]["call_rate"] for g in games) / n, 4)

    return {
        "games_analyzed": n,
        "seat": perspective_seat,
        "benchmark_engine": games[0]["benchmark_engine"],
        "avg_rating": avg_rating,
        "overall_grade": tier["grade"],
        "overall_tier_zh": tier["tier_zh"],
        "overall_comment": tier["comment"],
        "avg_rank": avg_rank,
        "avg_top1_agreement": avg_top1,
        "profile": {
            "win_rate": avg_win,
            "deal_in_rate": avg_deal_in,
            "riichi_rate": avg_riichi,
            "call_rate": avg_call,
        },
        "series": [
            {
                "filename": g["filename"],
                "rating": g["rating"],
                "grade": g["grade"],
                "tier_zh": g["tier_zh"],
                "final_rank": g["final_rank"],
                "top1_agreement": g["top1_agreement"],
                "blunder_count": g["blunder_count"],
                "decisions": g["decisions_evaluated"],
            }
            for g in games
        ],
        "elapsed_sec": round(time.perf_counter() - t0, 2),
    }
