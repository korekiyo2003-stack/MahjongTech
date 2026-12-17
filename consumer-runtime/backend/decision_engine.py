"""Consumer-side re-export of DecisionEngine and claim resolution utilities.

Reuses the canonical implementation in
`D:\\LocalAI\\1728729701\\core\\mortal_integration\\decision_engine.py`
without duplicating strategy or claim logic.
"""

from __future__ import annotations

from pathlib import Path
import sys

_CORE_1728 = Path(r"D:\LocalAI\1728729701\core")
if str(_CORE_1728) not in sys.path:
    sys.path.insert(0, str(_CORE_1728))

from mortal_integration.decision_engine import (  # noqa: E402,F401
    ActionCandidate,
    DecisionEngine,
    DecisionResult,
    StrategyManager,
    StrategyWeights,
    TenpaiSignals,
    build_call_tile_info,
    build_decision_and_risk_analysis,
    classify_chi_variant,
    compute_hand_efficiency_metrics,
    select_chi_combination,
)

__all__ = [
    "ActionCandidate",
    "DecisionEngine",
    "DecisionResult",
    "StrategyManager",
    "StrategyWeights",
    "TenpaiSignals",
    "build_call_tile_info",
    "build_decision_and_risk_analysis",
    "classify_chi_variant",
    "compute_hand_efficiency_metrics",
    "select_chi_combination",
]
