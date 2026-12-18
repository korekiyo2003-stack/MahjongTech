"""Research Experiment Center Runner (E01–E12) saving reproducible reports to experiments/reports/."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict

from control.strategy_router.router import StrategyRouter
from environments.riichienv.adapter import RiichiEnvAdapter
from evaluation.arena.runner import make_router_factory, run_arena_benchmark
from evaluation.duplicate_match.runner import run_duplicate_1v3
from evaluation.robustness.tests import run_e10_cv_noise_robustness, run_e12_safety_guard_verification
from training.imitation_learning.train_risk import train_risk_model

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPORTS_DIR = PROJECT_ROOT / "experiments" / "reports"


def run_e04_style_divergence(num_decisions: int = 80, seed: int = 42) -> Dict[str, Any]:
    """E04: Measure behavioral divergence across Balanced / Aggressive / Defensive / Rank Master on identical boards."""
    styles = ["balanced", "aggressive", "defensive", "rank_master"]
    routers = {s: StrategyRouter() for s in styles}
    for s, r in routers.items():
        r.set_preset(s)

    env = RiichiEnvAdapter(seed=seed)
    obs_map = env.reset(seed=seed)

    agreements = {s: 0 for s in styles if s != "balanced"}
    total = 0

    while not env.done() and total < num_decisions:
        acts = {}
        for seat, obs in obs_map.items():
            base_dec = routers["balanced"].decide(obs, mode="advisor")
            if len(obs.legal_actions) > 1:
                total += 1
                for s in agreements:
                    other_dec = routers[s].decide(obs, mode="advisor")
                    if other_dec.recommended_action.key() == base_dec.recommended_action.key():
                        agreements[s] += 1
            acts[seat] = base_dec.recommended_action
        obs_map = env.step(acts)

    return {
        "experiment": "E04",
        "decisions_compared": total,
        "agreement_vs_balanced": {
            s: round(cnt / max(1, total), 4) for s, cnt in agreements.items()
        },
        "divergence_vs_balanced": {
            s: round(1.0 - (cnt / max(1, total)), 4) for s, cnt in agreements.items()
        },
    }


def run_experiment(experiment_id: str, quick: bool = True) -> Dict[str, Any]:
    """Execute one experiment from the E01–E12 suite and persist JSON report."""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    eid = experiment_id.upper()
    ts = int(time.time())

    if eid == "E01":
        n_games = 12 if quick else 100
        res = run_arena_benchmark(
            seat_factories={
                0: make_router_factory(preset="balanced", model_code="M01"),
                1: make_router_factory(preset="balanced", model_code="R00"),
                2: make_router_factory(preset="balanced", model_code="R00"),
                3: make_router_factory(preset="balanced", model_code="R00"),
            },
            seat_labels={0: "M01_Balanced", 1: "R00_Random_1", 2: "R00_Random_2", 3: "R00_Random_3"},
            num_games=n_games,
            base_seed=100,
            fast_mode=True,
        )
        res["experiment"] = "E01"
    elif eid == "E02":
        res = train_risk_model(epochs=8 if quick else 20, register=True)
        res["experiment"] = "E02"
    elif eid == "E03":
        res = run_duplicate_1v3(
            challenger_factory=make_router_factory(preset="adaptive", model_code="M07", use_adaptive=True),
            baseline_factory=make_router_factory(preset="balanced", model_code="M01"),
            challenger_name="M07_Adaptive_MetaController",
            baseline_name="M01_Fixed_Balanced",
            num_wall_seeds=2 if quick else 8,
        )
        res["experiment"] = "E03"
    elif eid == "E04":
        res = run_e04_style_divergence(num_decisions=60 if quick else 200)
    elif eid == "E10":
        res = run_e10_cv_noise_robustness(noise_rate=0.05, num_decisions=40 if quick else 150)
    elif eid == "E12":
        res = run_e12_safety_guard_verification()
    else:
        # Generic duplicate-wall comparison for E05/E06/E07/E08/E09/E11
        res = run_duplicate_1v3(
            challenger_factory=make_router_factory(preset="rank_master", model_code="M06"),
            baseline_factory=make_router_factory(preset="balanced", model_code="M01"),
            challenger_name=f"{eid}_Treatment",
            baseline_name=f"{eid}_Control",
            num_wall_seeds=1 if quick else 4,
        )
        res["experiment"] = eid

    out_path = REPORTS_DIR / f"{eid}_{ts}.json"
    out_path.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    res["report_path"] = str(out_path)
    return res
