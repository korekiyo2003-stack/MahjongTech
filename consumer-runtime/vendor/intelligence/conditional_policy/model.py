"""Shared Backbone + Conditional Policy Network (Chapter 06.2, Track T3 & E04).

Architecture:
    Observation o (74x34) --> Shared Backbone (freezable) --\
                                                             +--> Conditional Decision Network --> logits pi_θ(a | o, c)
    Style Vector c (5-D)  --> Style Encoder (FiLM γ, β)   --/
where c = [c_attack, c_defense, c_speed, c_value, c_rank].
Adjusting style weights updates c without reloading the neural backbone.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
try:
    import torch
    import torch.nn as nn
    _NN_BASE = nn.Module
except ImportError:
    torch = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    _NN_BASE = object
_no_grad = (torch.no_grad if torch is not None else (lambda: (lambda fn: fn)))

from sdk.schemas.decision import StyleVector


class SharedBackbone(_NN_BASE):
    """Conv1D residual backbone extracting spatial tile-group features from (C, 34)."""

    def __init__(self, in_channels: int = 74, embed_dim: int = 128) -> None:
        super().__init__()
        self.stem = nn.Sequential(
            nn.Conv1d(in_channels, embed_dim, kernel_size=3, padding=1),
            nn.BatchNorm1d(embed_dim),
            nn.SiLU(),
        )
        self.block1 = nn.Sequential(
            nn.Conv1d(embed_dim, embed_dim, kernel_size=3, padding=1),
            nn.BatchNorm1d(embed_dim),
            nn.SiLU(),
            nn.Conv1d(embed_dim, embed_dim, kernel_size=3, padding=1),
            nn.BatchNorm1d(embed_dim),
        )
        self.act = nn.SiLU()

    def forward(self, obs_tensor: torch.Tensor) -> torch.Tensor:
        h = self.stem(obs_tensor)
        h = self.act(h + self.block1(h))
        return h.mean(dim=-1)  # (B, embed_dim)


class StyleEncoder(_NN_BASE):
    """Encodes 5-D strategy preference vector c into FiLM modulation parameters (gamma, beta)."""

    def __init__(self, style_dim: int = 5, embed_dim: int = 128) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(style_dim, 64),
            nn.SiLU(),
            nn.Linear(64, embed_dim * 2),
        )

    def forward(self, c: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        out = self.net(c)
        gamma, beta = out.chunk(2, dim=-1)
        return gamma, beta


class ConditionalPolicyNet(_NN_BASE):
    """Shared Backbone + Style Encoder + Conditional Decision Network π_θ(a | o, c)."""

    def __init__(
        self,
        in_channels: int = 74,
        style_dim: int = 5,
        embed_dim: int = 128,
        action_dim: int = 82,
    ) -> None:
        super().__init__()
        self.backbone = SharedBackbone(in_channels=in_channels, embed_dim=embed_dim)
        self.style_encoder = StyleEncoder(style_dim=style_dim, embed_dim=embed_dim)
        self.decision_head = nn.Sequential(
            nn.Linear(embed_dim, embed_dim),
            nn.SiLU(),
            nn.Linear(embed_dim, action_dim),
        )
        self.value_head = nn.Sequential(
            nn.Linear(embed_dim, 64),
            nn.SiLU(),
            nn.Linear(64, 1),
        )

    def freeze_backbone(self, freeze: bool = True) -> None:
        for param in self.backbone.parameters():
            param.requires_grad = not freeze

    def forward(
        self,
        obs_tensor: torch.Tensor,
        style_vector: torch.Tensor,
        action_mask: Optional[torch.Tensor] = None,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        feat = self.backbone(obs_tensor)
        gamma, beta = self.style_encoder(style_vector)
        conditioned = feat * (1.0 + gamma) + beta
        logits = self.decision_head(conditioned)
        if action_mask is not None:
            logits = logits.masked_fill(~action_mask, -1e9)
        value = self.value_head(conditioned).squeeze(-1)
        return logits, value

    @_no_grad()
    def predict_probs(
        self,
        obs_np: np.ndarray,
        style: StyleVector,
        mask_np: Optional[np.ndarray] = None,
    ) -> np.ndarray:
        device = next(self.parameters()).device
        x = torch.from_numpy(obs_np).float().unsqueeze(0).to(device)
        c = torch.tensor([style.as_list()], dtype=torch.float32, device=device)
        m = (
            torch.from_numpy(mask_np).bool().unsqueeze(0).to(device)
            if mask_np is not None
            else None
        )
        logits, _ = self.forward(x, c, m)
        probs = torch.softmax(logits, dim=-1).squeeze(0).cpu().numpy()
        return probs

    def save_checkpoint(self, path: str | Path, metadata: Optional[dict] = None) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        torch.save(
            {"model_state_dict": self.state_dict(), "metadata": metadata or {}},
            str(p),
        )
