"""Production-Grade Edge-Case Auto-Pilot Controller (Manual ON/OFF, Adaptive Thinking, Human Takeover).

Handles all real Riichi Mahjong & runtime situations cleanly:
  - Natural configurable thinking intervals (base_think_ms ± jitter) with context-aware pacing
    (fast forced tsumogiri, crisp win confirmation, deliberate pauses on opponent Riichi,
     close score margins, call/Riichi decisions, and South 4 All-Last).
  - Human confirmation gates (optional pause before Riichi, Chi/Pon/Kan, or high-danger discards).
  - Respectful human takeover when the user clicks a tile manually.
  - Full state-version freshness verification, timeout protection, Emergency Stop cancellation,
    and consecutive-error circuit breaker.
  - Pluggable strategy scripts (Hybrid Router, Adaptive M07, Neural Conditional M09,
    Ultra-Safe Fold, Speed Efficiency).
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from core.events.mjai import UnifiedAction
from core.observation.models import UnifiedObservation
from core.rules.rank import analyze_rank_situation
from sdk.schemas.decision import DecisionResponse, StrategyWeights

AutoPilotStatusKind = Literal[
    "off",
    "thinking",
    "waiting_confirm",
    "paused_human",
    "paused_guard",
    "game_over",
]


class AutoPilotConfig(BaseModel):
    enabled: bool = False
    script_id: str = "hybrid_router"  # hybrid_router | adaptive_meta | neural_conditional | ultra_safe_fold | speed_efficiency
    base_think_ms: int = Field(default=650, ge=80, le=5000)
    jitter_ratio: float = Field(default=0.25, ge=0.0, le=0.6)
    adaptive_pacing: bool = True
    min_think_ms: int = Field(default=120, ge=50, le=1000)
    max_think_ms: int = Field(default=4000, ge=500, le=10000)

    # Edge-case confirmation & takeover gates
    auto_win: bool = True
    confirm_before_riichi: bool = False
    confirm_before_call: bool = False
    confirm_on_high_danger: bool = False
    danger_pause_threshold: float = Field(default=0.16, ge=0.02, le=0.60)
    pause_on_human_action: bool = True
    auto_new_game: bool = False
    between_games_delay_ms: int = Field(default=2200, ge=500, le=10000)
    between_games_jitter_ms: int = Field(default=0, ge=0, le=10000)
    enable_idle_pause: bool = False
    idle_min_ms: int = Field(default=800, ge=0, le=10000)
    idle_max_ms: int = Field(default=3500, ge=0, le=20000)
    max_consecutive_errors: int = Field(default=3, ge=1, le=10)


AVAILABLE_SCRIPTS: List[Dict[str, str]] = [
    {
        "id": "mortal_konten",
        "name": "魂天级全自动脚本 (Mortal v3 + 当前流派)",
        "description": "以天凤凤凰卓 Mortal v3 魂天引擎 + tenpai.onnx 为核心基准，融合当前所选实用流派执行",
    },
    {
        "id": "hybrid_router",
        "name": "实时策略终端脚本 (跟随右侧流派/模型)",
        "description": "实时读取当前模型与策略权重，切换流派即时生效",
    },
    {
        "id": "adaptive_meta",
        "name": "动态攻守元控制脚本 (M07 Adaptive)",
        "description": "根据巡目、对手立直、南四顺位自动切换攻守，带滞回防抖动",
    },
    {
        "id": "neural_conditional",
        "name": "CUDA 条件神经网络策略 (M09 Neural)",
        "description": "调用 RTX 5070 Ti 训练的多风格条件策略网络 + 风险融合执行",
    },
    {
        "id": "ultra_safe_fold",
        "name": "极限避铳防守脚本 (Ultra-Safe)",
        "description": "面对立直严格优先现物/筋牌/低放铳神经预测牌，大幅降低四位率",
    },
    {
        "id": "speed_efficiency",
        "name": "极速效率速攻脚本 (Speed Rush)",
        "description": "最大化进张与副露提速，优先抢先听牌与和牌兑现",
    },
]


def compute_adaptive_think_delay(
    obs: UnifiedObservation,
    decision: DecisionResponse,
    cfg: AutoPilotConfig,
    rng: Optional[random.Random] = None,
) -> tuple[int, str]:
    """Compute realistic context-aware thinking delay (ms) and human-readable pacing reason."""
    r = rng or random.Random()
    base = float(cfg.base_think_ms)
    rec = decision.recommended_action
    cands = decision.candidates

    if not cfg.adaptive_pacing:
        if cfg.enable_idle_pause:
            lo = min(cfg.idle_min_ms, cfg.idle_max_ms)
            hi = max(cfg.idle_min_ms, cfg.idle_max_ms)
            raw = r.uniform(lo, hi) * (1.0 + r.uniform(-cfg.jitter_ratio, cfg.jitter_ratio))
            delay = int(max(lo, min(hi, raw)))
            return delay, "拟人待机节拍思考"
        jitter = 1.0 + r.uniform(-cfg.jitter_ratio, cfg.jitter_ratio)
        delay = int(max(cfg.min_think_ms, min(cfg.max_think_ms, base * jitter)))
        return delay, "固定节拍思考"

    pub = obs.public_table
    opp_riichi = any(pub.riichi_declared[s] for s in range(4) if s != obs.seat)
    top_danger = 0.0
    if cands:
        top_danger = float(cands[0].metrics.probability.get("deal_in_probability", 0.0))

    score_margin = (
        (cands[0].final_score - cands[1].final_score)
        if len(cands) >= 2
        else 99.0
    )
    rank_sit = analyze_rank_situation(
        scores=pub.scores,
        self_seat=obs.seat,
        round_wind=pub.round_wind_index,
        kyoku=pub.kyoku,
    )

    if len(obs.legal_actions) <= 1:
        mult, reason = 0.28, "唯一合法动作快速响应"
    elif obs.own_hand.is_riichi and rec.type == "discard":
        mult, reason = 0.32, "自家立直自动摸切"
    elif rec.type in ("tsumo", "ron"):
        mult, reason = 0.48, "确认和牌兑现"
    elif opp_riichi and top_danger >= 0.10:
        mult, reason = 1.65, f"对手立直高危局面（放铳率 {top_danger:.1%}）审慎避铳"
    elif rank_sit.is_all_last and (rank_sit.self_rank in (1, 4)):
        mult, reason = 1.55, f"南四局第 {rank_sit.self_rank} 位关键顺位评估"
    elif rec.type in ("riichi", "chi", "pon", "ankan", "kakan", "daiminkan"):
        mult, reason = 1.48, f"关键动作抉择（{rec.type.upper()}）"
    elif score_margin < 2.5:
        mult, reason = 1.40, f"前二候选分差仅 {score_margin:.1f}，深度比对"
    elif pub.turn <= 5 and not opp_riichi:
        mult, reason = 0.80, "早巡明确牌效率切牌"
    else:
        mult, reason = 1.0, "常规中盘节奏"

    jitter = 1.0 + r.uniform(-cfg.jitter_ratio, cfg.jitter_ratio)
    lo_ms = max(cfg.min_think_ms, cfg.idle_min_ms) if cfg.enable_idle_pause else cfg.min_think_ms
    hi_ms = max(lo_ms, min(cfg.max_think_ms, cfg.idle_max_ms)) if cfg.enable_idle_pause else cfg.max_think_ms
    delay_ms = int(max(lo_ms, min(hi_ms, base * mult * jitter)))
    return delay_ms, reason


def evaluate_confirmation_gate(
    obs: UnifiedObservation,
    decision: DecisionResponse,
    cfg: AutoPilotConfig,
) -> Optional[str]:
    """Return a human-readable pause reason if a user confirmation gate triggers, else None."""
    rec = decision.recommended_action
    cands = decision.candidates
    pub = obs.public_table
    opp_riichi = any(pub.riichi_declared[s] for s in range(4) if s != obs.seat)
    top_danger = float(cands[0].metrics.probability.get("deal_in_probability", 0.0)) if cands else 0.0

    if rec.type in ("tsumo", "ron") and not cfg.auto_win:
        return f"已关闭自动和牌，请手动确认 {rec.type.upper()}"

    if rec.type == "riichi" and cfg.confirm_before_riichi:
        return "触发立直前人工确认开关：请确认是否宣告立直"

    if rec.type in ("chi", "pon", "ankan", "kakan", "daiminkan") and cfg.confirm_before_call:
        return f"触发鸣牌前人工确认开关：AI 建议 {rec.type.upper()}({rec.tile or '-'})"

    if (
        cfg.confirm_on_high_danger
        and rec.type == "discard"
        and opp_riichi
        and top_danger >= cfg.danger_pause_threshold
    ):
        return (
            f"触发高危放铳保护：对手立直且推荐切 {rec.tile} 放铳率达 {top_danger:.1%} "
            f"(>= 阈值 {cfg.danger_pause_threshold:.0%})"
        )
    return None


@dataclass
class AutoPilotSessionStats:
    actions_executed: int = 0
    games_completed: int = 0
    human_takeovers: int = 0
    confirm_pauses: int = 0
    consecutive_errors: int = 0
    ranks_history: List[int] = field(default_factory=list)
    total_think_ms: int = 0

    def to_dict(self) -> Dict[str, Any]:
        avg_rk = (
            round(sum(self.ranks_history) / len(self.ranks_history), 2)
            if self.ranks_history
            else 0.0
        )
        avg_think = (
            round(self.total_think_ms / self.actions_executed, 1)
            if self.actions_executed > 0
            else 0.0
        )
        return {
            "actions_executed": self.actions_executed,
            "games_completed": self.games_completed,
            "human_takeovers": self.human_takeovers,
            "confirm_pauses": self.confirm_pauses,
            "consecutive_errors": self.consecutive_errors,
            "avg_rank": avg_rk,
            "avg_think_ms": avg_think,
        }


class AutoPilotController:
    """Async background Auto-Pilot coordinator driving live local simulator sessions safely."""

    def __init__(self) -> None:
        self.config = AutoPilotConfig()
        self.status: AutoPilotStatusKind = "off"
        self.status_reason: str = "全自动打牌已关闭（手动模式）"
        self.pacing_reason: str = ""
        self.planned_action: Optional[UnifiedAction] = None
        self.planned_state_version: Optional[int] = None
        self.think_total_ms: int = 0
        self.think_started_ms: int = 0
        self.stats = AutoPilotSessionStats()

        self._task: Optional[asyncio.Task[None]] = None
        self._rng = random.Random()
        self._confirm_approved_version: Optional[int] = None

    def snapshot(self) -> Dict[str, Any]:
        now_ms = int(time.time() * 1000)
        elapsed = max(0, now_ms - self.think_started_ms) if self.status == "thinking" else 0
        remaining = max(0, self.think_total_ms - elapsed) if self.status == "thinking" else 0
        progress = (
            min(1.0, elapsed / max(1, self.think_total_ms))
            if self.status == "thinking"
            else (1.0 if self.status == "waiting_confirm" else 0.0)
        )
        return {
            "enabled": self.config.enabled,
            "status": self.status,
            "status_reason": self.status_reason,
            "pacing_reason": self.pacing_reason,
            "think_total_ms": self.think_total_ms,
            "think_remaining_ms": remaining,
            "think_progress": round(progress, 3),
            "planned_action": self.planned_action.model_dump() if self.planned_action else None,
            "config": self.config.model_dump(),
            "stats": self.stats.to_dict(),
            "available_scripts": AVAILABLE_SCRIPTS,
        }

    def update_config(self, patch: Dict[str, Any]) -> AutoPilotConfig:
        merged = self.config.model_dump()
        merged.update({k: v for k, v in patch.items() if v is not None})
        self.config = AutoPilotConfig.model_validate(merged)
        return self.config

    def notify_human_action(self) -> None:
        """Called when the user manually clicks a tile or candidate button."""
        if self.config.enabled and self.config.pause_on_human_action:
            self.stats.human_takeovers += 1
            self.config.enabled = False
            self.status = "paused_human"
            self.status_reason = "检测到人工接管操作，已平滑暂停全自动打牌"
            self.planned_action = None
            self._cancel_task()

    def notify_emergency_stop(self, reason: str) -> None:
        self.config.enabled = False
        self.status = "paused_guard"
        self.status_reason = f"紧急停止已触发（{reason}），已立即取消自动托管"
        self.planned_action = None
        self._cancel_task()

    def approve_pending_confirmation(self) -> None:
        if self.status == "waiting_confirm" and self.planned_state_version is not None:
            self._confirm_approved_version = self.planned_state_version

    def stop(self, reason: str = "用户手动关闭全自动打牌") -> None:
        self.config.enabled = False
        self.status = "off"
        self.status_reason = reason
        self.pacing_reason = ""
        self.planned_action = None
        self._cancel_task()

    def _cancel_task(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    def start(
        self,
        get_turn_context: Callable[[], Dict[str, Any]],
        execute_action: Callable[[UnifiedAction, int], Awaitable[Dict[str, Any]]],
        reset_next_game: Callable[[int], Awaitable[Dict[str, Any]]],
        broadcast_state: Callable[[str], Awaitable[None]],
    ) -> None:
        """Start the background async Auto-Pilot loop."""
        self.config.enabled = True
        self.stats.consecutive_errors = 0
        self.status = "thinking"
        self.status_reason = f"全自动打牌已启动（脚本: {self.config.script_id}）"
        self._cancel_task()
        self._task = asyncio.create_task(
            self._run_loop(get_turn_context, execute_action, reset_next_game, broadcast_state)
        )

    async def _run_loop(
        self,
        get_turn_context: Callable[[], Dict[str, Any]],
        execute_action: Callable[[UnifiedAction, int], Awaitable[Dict[str, Any]]],
        reset_next_game: Callable[[int], Awaitable[Dict[str, Any]]],
        broadcast_state: Callable[[str], Awaitable[None]],
    ) -> None:
        try:
            while self.config.enabled:
                ctx = get_turn_context()
                if ctx.get("guard_stopped"):
                    self.notify_emergency_stop("execution_guard")
                    await broadcast_state("autopilot_stopped")
                    return

                if ctx.get("done"):
                    ranks = ctx.get("ranks") or []
                    seat = int(ctx.get("focus_seat", 0))
                    if 0 <= seat < len(ranks):
                        self.stats.ranks_history.append(int(ranks[seat]))
                    self.stats.games_completed += 1
                    self.status = "game_over"
                    self.planned_action = None
                    if self.config.auto_new_game:
                        next_seed = int(ctx.get("seed", 42)) + 1
                        j = int(self.config.between_games_jitter_ms or 0)
                        wait_ms = max(200, int(self.config.between_games_delay_ms) + (self._rng.randint(-j, j) if j > 0 else 0))
                        self.status_reason = (
                            f"本半庄终局（第 {ranks[seat] if seat < len(ranks) else '-'} 位），"
                            f"{wait_ms} ms 后自动开启 Seed={next_seed}"
                        )
                        await broadcast_state("autopilot_game_over")
                        await asyncio.sleep(wait_ms / 1000.0)
                        if not self.config.enabled:
                            return
                        await reset_next_game(next_seed)
                        continue
                    else:
                        self.config.enabled = False
                        self.status_reason = "本半庄已完成并自动保存牌谱至 Replay Lab，自动托管已停止"
                        await broadcast_state("autopilot_game_over")
                        return

                obs: Optional[UnifiedObservation] = ctx.get("observation")
                dec: Optional[DecisionResponse] = ctx.get("decision")
                if obs is None or dec is None:
                    await asyncio.sleep(0.15)
                    continue

                ver = obs.public_table.state_version
                # Check human confirmation gates unless user explicitly approved this state_version
                if self._confirm_approved_version != ver:
                    gate_reason = evaluate_confirmation_gate(obs, dec, self.config)
                    if gate_reason is not None:
                        if self.status != "waiting_confirm":
                            self.stats.confirm_pauses += 1
                        self.status = "waiting_confirm"
                        self.status_reason = gate_reason
                        self.planned_action = dec.recommended_action
                        self.planned_state_version = ver
                        await broadcast_state("autopilot_waiting_confirm")
                        await asyncio.sleep(0.25)
                        continue

                # Compute natural context-aware thinking delay
                delay_ms, pacing = compute_adaptive_think_delay(obs, dec, self.config, self._rng)
                self.status = "thinking"
                self.pacing_reason = pacing
                self.status_reason = f"{pacing} · 计划执行 {dec.recommended_action.type}({dec.recommended_action.tile or '-'})"
                self.planned_action = dec.recommended_action
                self.planned_state_version = ver
                self.think_total_ms = delay_ms
                self.think_started_ms = int(time.time() * 1000)
                await broadcast_state("autopilot_thinking")

                # Slice sleep into small chunks so kill-switch / pause reacts within 50 ms
                slept = 0
                while slept < delay_ms:
                    if not self.config.enabled:
                        return
                    chunk = min(60, delay_ms - slept)
                    await asyncio.sleep(chunk / 1000.0)
                    slept += chunk

                # Re-verify state freshness right before executing
                latest_ctx = get_turn_context()
                if latest_ctx.get("guard_stopped") or not self.config.enabled:
                    return
                latest_obs: Optional[UnifiedObservation] = latest_ctx.get("observation")
                if latest_obs is None or latest_obs.public_table.state_version != ver:
                    # Board changed while thinking -> re-evaluate cleanly without firing stale action
                    continue

                try:
                    await execute_action(dec.recommended_action, ver)
                    self.stats.actions_executed += 1
                    self.stats.total_think_ms += delay_ms
                    self.stats.consecutive_errors = 0
                    self._confirm_approved_version = None
                except Exception as exc:
                    self.stats.consecutive_errors += 1
                    if self.stats.consecutive_errors >= self.config.max_consecutive_errors:
                        self.config.enabled = False
                        self.status = "paused_guard"
                        self.status_reason = f"连续异常熔断 ({self.stats.consecutive_errors} 次): {exc}"
                        await broadcast_state("autopilot_error_break")
                        return
                    await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            return
