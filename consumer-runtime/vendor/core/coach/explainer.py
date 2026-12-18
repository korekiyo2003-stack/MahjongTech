"""Beginner Teaching Coach & Hand Composition Explainer (新手入门日麻教学流).

Analyzes the player's exact hand structure (面子 / 两面好形 / 愚形搭子 / 对子 / 孤张)
and generates clear, actionable Chinese teaching explanations for every decision:
  - Why cut tile A instead of runner-up tile B (shanten, ukeire delta, safety delta)
  - Hand block breakdown (sets, ryanmen, kanchan/penchan, pairs, isolated tiles)
  - Target yaku roadmap (立直 / 断幺九 / 平和 / 役牌 / 混一色 / 七对子 / 宝牌)
  - Call / Riichi / Defense lesson tailored to the live board state
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation
from core.rules.tiles import (
    TILE34_TO_ZH,
    dora_indicator_to_dora,
    is_honor,
    is_terminal,
    mjai_to_tile34,
    mjai_to_zh,
    tile34_to_zh,
    tiles_mjai_to_counts34,
)
from sdk.schemas.decision import CandidateDecision


@dataclass
class HandBlockDecomposition:
    completed_sets: List[str] = field(default_factory=list)   # 面子（顺子/刻子）
    good_shapes: List[str] = field(default_factory=list)      # 两面好形搭子
    weak_shapes: List[str] = field(default_factory=list)      # 边张/坎张愚形
    pairs: List[str] = field(default_factory=list)            # 对子/雀头候选
    isolated_tiles: List[str] = field(default_factory=list)   # 孤张（优先处理候选）

    def to_dict(self) -> Dict[str, List[str]]:
        return {
            "completed_sets": self.completed_sets,
            "good_shapes": self.good_shapes,
            "weak_shapes": self.weak_shapes,
            "pairs": self.pairs,
            "isolated_tiles": self.isolated_tiles,
        }


def decompose_hand_blocks(hand_mjai: Sequence[str]) -> HandBlockDecomposition:
    """Greedy interpretable hand-block decomposition for beginner teaching visualization."""
    counts = tiles_mjai_to_counts34(hand_mjai)
    dec = HandBlockDecomposition()

    # 1. Extract triplets (刻子)
    for t in range(34):
        if counts[t] >= 3:
            dec.completed_sets.append(f"{tile34_to_zh(t)}×3(刻子)")
            counts[t] -= 3

    # 2. Extract sequences (顺子)
    for suit in range(3):
        base = suit * 9
        for r in range(7):
            while counts[base + r] > 0 and counts[base + r + 1] > 0 and counts[base + r + 2] > 0:
                dec.completed_sets.append(
                    f"{r+1}{r+2}{r+3}{'万筒索'[suit]}(顺子)"
                )
                counts[base + r] -= 1
                counts[base + r + 1] -= 1
                counts[base + r + 2] -= 1

    # 3. Extract pairs (对子)
    for t in range(34):
        while counts[t] >= 2:
            dec.pairs.append(f"{tile34_to_zh(t)}对")
            counts[t] -= 2

    # 4. Extract two-tile taatsu (两面好形 vs 边张/坎张愚形)
    for suit in range(3):
        base = suit * 9
        suit_zh = "万筒索"[suit]
        for r in range(8):
            if counts[base + r] > 0 and counts[base + r + 1] > 0:
                counts[base + r] -= 1
                counts[base + r + 1] -= 1
                if r == 0 or r == 7:
                    dec.weak_shapes.append(f"{r+1}{r+2}{suit_zh}(边张)")
                else:
                    dec.good_shapes.append(f"{r+1}{r+2}{suit_zh}(两面)")
        for r in range(7):
            if counts[base + r] > 0 and counts[base + r + 2] > 0:
                counts[base + r] -= 1
                counts[base + r + 2] -= 1
                dec.weak_shapes.append(f"{r+1}{r+3}{suit_zh}(坎张)")

    # 5. Remaining single tiles = isolated (孤张)
    for t in range(34):
        for _ in range(counts[t]):
            tag = "(字牌)" if is_honor(t) else ("(幺九)" if is_terminal(t) else "")
            dec.isolated_tiles.append(f"{tile34_to_zh(t)}{tag}")

    return dec


def _action_zh(act: UnifiedAction) -> str:
    m = {
        "discard": "切",
        "riichi": "立直",
        "chi": "吃",
        "pon": "碰",
        "ankan": "暗杠",
        "kakan": "加杠",
        "daiminkan": "大明杠",
        "ron": "荣和",
        "tsumo": "自摸",
        "pass": "跳过",
        "kyushu_kyuhai": "九种九牌流局",
    }
    prefix = m.get(act.type, act.type)
    return f"{prefix} {mjai_to_zh(act.tile)}" if act.tile else prefix


def generate_coaching_lesson(
    obs: UnifiedObservation,
    candidates: Sequence[CandidateDecision],
) -> Dict[str, object]:
    """Build a structured, beginner-friendly Chinese Riichi Mahjong lesson for the current turn."""
    blocks = decompose_hand_blocks(obs.own_hand.tiles)
    if not candidates:
        return {
            "headline": "当前无可分析动作",
            "why_best": "",
            "vs_runner_up": "",
            "yaku_guide": "",
            "defense_tip": "",
            "hand_blocks": blocks.to_dict(),
            "key_concept": "基础牌理",
        }

    top = candidates[0]
    runner = candidates[1] if len(candidates) >= 2 else None
    act = top.action
    hand = obs.own_hand
    pub = obs.public_table
    opp_riichi_seats = [s for s in range(4) if s != obs.seat and pub.riichi_declared[s]]
    dora_t34s = {
        dora_indicator_to_dora(mjai_to_tile34(ind))
        for ind in pub.dora_indicators
        if ind and ind != "?"
    }

    # 1. Core reason & concept
    top_p_deal = float(top.metrics.probability.get("deal_in_probability", 0.0))
    concept = "牌效率基础"

    if act.type in ("tsumo", "ron"):
        headline = f"立即{_action_zh(act)}，稳稳兑现和牌收益！"
        why_best = f"当前手牌已满足和牌条件（预计 {hand.expected_win_points} 点），立即可直接落袋为安。"
        concept = "和牌兑现"
    elif act.type == "riichi":
        headline = "果断宣告【立直】，放大打点并向三家施压"
        why_best = (
            f"当前门清听牌（待牌：{'、'.join(mjai_to_zh(w) for w in hand.waits) or '见手牌'}），"
            "立直不仅白送 1 番，还附带一发与里宝牌的高打点期望，同时迫使对手弃和。"
        )
        concept = "先制立直原则"
    elif act.type in ("pon", "chi"):
        headline = f"建议{_action_zh(act)}提速，缩短听牌距离"
        why_best = (
            f"{top.explanation}。鸣牌虽失去门清（无法立直），但手牌已有明确役种或高宝牌打点时，"
            "抢先听牌的综合收益高于继续门清慢摸。"
        )
        concept = "副露与门清权衡"
    elif act.type == "pass":
        headline = "建议【跳过】本次鸣牌，保留门清与防守弹性"
        why_best = (
            "强行吃碰会减少手牌防守余量并失去立直资格；若鸣牌后缺稳定役种或未明显改善进张，跳过更优。"
        )
        concept = "门清价值与手牌弹性"
    elif act.type == "discard" and act.tile:
        t34 = mjai_to_tile34(act.tile)
        tile_zh = mjai_to_zh(act.tile)
        if opp_riichi_seats and top_p_deal <= 0.025:
            headline = f"防守优先：切安全牌 {tile_zh}（放铳率 {top_p_deal:.1%}）"
            why_best = (
                f"场上已有对手立直，当前自身 {hand.shanten} 向听，盲目对攻期望为负。"
                f"切 {tile_zh} 属于高安全度牌，能无痛度过危险巡目。"
            )
            concept = "对手立直弃和与兜牌"
        elif is_honor(t34) and any(tile_zh in x for x in blocks.isolated_tiles):
            headline = f"先切孤张字牌 {tile_zh}，保留数牌联络与进张"
            why_best = (
                f"单张孤字无法组成顺子，留着几乎不增加进张。切 {tile_zh} 后保持 {top.shanten_after} 向听、"
                f"{top.ukeire_after or 0} 枚有效进张，最大限度保留两面好形的发展空间。"
            )
            concept = "孤张处理顺序（字牌→幺九→中张）"
        elif is_terminal(t34):
            headline = f"切幺九边张 {tile_zh}，向中张靠拢并兼顾断幺九"
            why_best = (
                f"1、9 牌只能单向构成顺子，牌效远不如 3–7 中张。切 {tile_zh} 后保持 {top.shanten_after} 向听"
                f"（有效进张 {top.ukeire_after or 0} 枚），同时为断幺九和平和留出路线。"
            )
            concept = "中张牌效优势"
        else:
            headline = f"综合最优：切 {tile_zh}（综合分 {top.final_score:.1f}）"
            why_best = (
                f"切 {tile_zh} 后为 {top.shanten_after} 向听、有效进张 {top.ukeire_after or 0} 枚"
                f"（主要有效牌：{'、'.join(mjai_to_zh(x) for x in top.effective_tiles[:6]) or '见进张表'}），"
                f"放铳风险 {top_p_deal:.1%}。"
            )
            concept = "五搭子理论与牌效平衡"
        if t34 in dora_t34s:
            why_best += " 注意：这张是宝牌，除非出于防守或听牌必要，平时尽量保留宝牌提高打点。"
    else:
        headline = f"建议执行：{_action_zh(act)}"
        why_best = top.explanation

    # 2. Comparison vs runner-up candidate
    vs_runner = ""
    if runner is not None:
        r_act = _action_zh(runner.action)
        score_diff = top.final_score - runner.final_score
        r_deal = float(runner.metrics.probability.get("deal_in_probability", 0.0))
        diffs: List[str] = []
        if top.ukeire_after is not None and runner.ukeire_after is not None:
            u_diff = top.ukeire_after - runner.ukeire_after
            if u_diff > 0:
                diffs.append(f"多 {u_diff} 枚进张")
            elif u_diff < 0:
                diffs.append(f"少 {-u_diff} 枚进张但更安全/打点更优")
        if r_deal - top_p_deal >= 0.02:
            diffs.append(f"放铳率低 {(r_deal - top_p_deal) * 100:.1f}%")
        detail = f"（{'，'.join(diffs)}）" if diffs else ""
        if score_diff < 2.0:
            vs_runner = f"次优选择 {r_act}（{runner.final_score:.1f} 分）与首选非常接近{detail}，实战中按个人风格微调均可。"
        else:
            vs_runner = f"对比次优 {r_act}（{runner.final_score:.1f} 分），首选领先 {score_diff:.1f} 分{detail}。"

    # 3. Yaku & block roadmap
    yaku_str = " / ".join(hand.potential_yaku) if hand.potential_yaku else "先凑齐 4 面子 + 1 雀头，保持门清争取立直"
    yaku_guide = (
        f"当前拆解：{len(blocks.completed_sets)} 组面子、{len(blocks.good_shapes)} 组两面好形、"
        f"{len(blocks.weak_shapes)} 组愚形、{len(blocks.pairs)} 对子、{len(blocks.isolated_tiles)} 张孤张。"
        f" 推荐成役路线：{yaku_str}（当前估番约 {hand.estimated_han:.1f} 番）。"
    )

    # 4. Defense lesson
    if opp_riichi_seats:
        defense_tip = (
            f"警报：座 {', '.join(str(s) for s in opp_riichi_seats)} 已宣告立直！"
            " 新手防守铁律：先找对方牌河【现物】（100% 不放铳）→ 其次看【筋牌 / 壁牌 / 多枚已现字牌】→ 严禁无听牌硬冲中张生张宝牌。"
        )
    elif any(len(pub.melds[s]) >= 2 for s in range(4) if s != obs.seat):
        defense_tip = "场上已有对手 2 副露以上，随时可能听牌；切生张中张与宝牌前先观察对方河牌特征（如是否在做混一色或断幺）。"
    else:
        defense_tip = "目前桌面无人立直，属于安全推进期，可专注最大化手牌牌效率与立直速度。"

    return {
        "headline": headline,
        "key_concept": concept,
        "why_best": why_best,
        "vs_runner_up": vs_runner,
        "yaku_guide": yaku_guide,
        "defense_tip": defense_tip,
        "hand_blocks": blocks.to_dict(),
    }
