"""Consumer-side re-export of DecisionEngine and claim resolution utilities."""

from __future__ import annotations

from pathlib import Path
import sys

_VENDOR_ROOT = Path(__file__).resolve().parents[1] / "vendor"
if _VENDOR_ROOT.is_dir() and str(_VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(_VENDOR_ROOT))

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
