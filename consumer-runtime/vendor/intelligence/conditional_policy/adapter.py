"""Live L2 Intelligence Adapter wrapping trained ConditionalPolicyNet (M09) on CUDA/CPU."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

import numpy as np
try:
    import torch
except ImportError:
    torch = None  # type: ignore[assignment]

from intelligence.device import inference_device

from core.observation.models import UnifiedObservation
from intelligence.base import BaseIntelligenceModel, ModelEvaluationOutput, RawActionEstimate
from intelligence.conditional_policy.model import ConditionalPolicyNet
from intelligence.rule_agent.agent import RuleEngineModel
from sdk.schemas.decision import StyleVector


class ConditionalPolicyAdapter(BaseIntelligenceModel):
    """Runs live inference with a trained SharedBackbone + FiLM StyleEncoder checkpoint (M09)."""

    model_id = "M09_conditional_neural"
    backend = "conditional_policy_cuda"
    includes_risk_and_rank = False

    def __init__(
        self,
        checkpoint_path: Optional[str | Path] = None,
        device: Optional[str] = None,
    ) -> None:
        self.device = inference_device(device)
        self._fallback = RuleEngineModel()
        self._model: Optional[ConditionalPolicyNet] = None
        self._checkpoint_name: str = ""
        self._active_style: StyleVector = StyleVector()

        if checkpoint_path and Path(checkpoint_path).exists():
            self.load_checkpoint(checkpoint_path)

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def checkpoint_name(self) -> str:
        return self._checkpoint_name

    def set_style(self, style: StyleVector) -> None:
        self._active_style = style

    def load_checkpoint(self, path: str | Path) -> None:
        p = Path(path)
        model = ConditionalPolicyNet().to(self.device)
        ckpt = torch.load(str(p), map_location=self.device, weights_only=True)
        model.load_state_dict(ckpt["model_state_dict"] if "model_state_dict" in ckpt else ckpt)
        model.eval()
        self._model = model
        self._checkpoint_name = p.name
        self.backend = f"conditional_policy_{self.device.type}"

    def evaluate(
        self,
        obs: UnifiedObservation,
        feature_tensor: Optional[np.ndarray] = None,
        action_mask: Optional[np.ndarray] = None,
        style: Optional[StyleVector] = None,
    ) -> ModelEvaluationOutput:
        # Always compute rule baseline for rich win_prob / expected_points metadata
        rule_out = self._fallback.evaluate(obs)
        if self._model is None or feature_tensor is None:
            return ModelEvaluationOutput(
                model_id=self.model_id,
                backend="conditional_fallback_rule",
                estimates=rule_out.estimates,
                includes_risk_and_rank=False,
                raw_metadata={"loaded": self.is_loaded, "has_tensor": feature_tensor is not None},
            )

        c_vec = style or self._active_style
        probs = self._model.predict_probs(feature_tensor, c_vec, mask_np=action_mask)
        max_p = max(1e-6, float(np.max(probs)))

        estimates: Dict[str, RawActionEstimate] = {}
        for act in obs.legal_actions:
            base = rule_out.estimates.get(act.key())
            aid = act.encoded_action_id
            if aid is not None and 0 <= aid < len(probs):
                p = float(probs[aid])
                # Smoothly normalize probability relative to top candidate into [0.15, 0.98]
                rel = (p / max_p) ** 0.45
                q_neural = min(0.98, max(0.10, 0.18 + 0.80 * rel))
                # Blend lightly with rule baseline for out-of-distribution edge stability
                q_val = 0.78 * q_neural + 0.22 * (base.q_value if base else 0.5)
                note = f"M09 条件网络概率 {p:.1%}" + (f" · {base.note}" if base and base.note else "")
                estimates[act.key()] = RawActionEstimate(
                    action=act,
                    q_value=round(q_val, 4),
                    win_prob=base.win_prob if base else round(min(0.7, p), 4),
                    expected_points=base.expected_points if base else float(obs.own_hand.expected_win_points or 3900),
                    uncertainty=round(max(0.04, 0.22 * (1.0 - p)), 4),
                    source=self.backend,
                    note=note,
                )
            elif base is not None:
                estimates[act.key()] = base

        return ModelEvaluationOutput(
            model_id=self.model_id,
            backend=f"{self.backend}:{self._checkpoint_name}",
            estimates=estimates,
            includes_risk_and_rank=False,
            raw_metadata={"checkpoint": self._checkpoint_name, "device": str(self.device)},
        )
