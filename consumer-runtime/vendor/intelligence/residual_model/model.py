"""Residual Value Learning Module (L2 Intelligence, Track T1 & Experiment E06).

Learns a bounded residual correction ΔQ(o, a) added onto a frozen baseline Q_base(o, a):
    Q_total(o, a) = clip(Q_base(o, a) + alpha * tanh(ΔQ_θ(o, a)), 0, 1)
Zero-initialized final layer ensures exact baseline equivalence at step 0.
"""

from __future__ import annotations

try:
    import torch
    import torch.nn as nn
    _NN_BASE = nn.Module
except ImportError:
    torch = None
    nn = None
    _NN_BASE = object


class ResidualValueNet(_NN_BASE):
    """PyTorch residual value head over compact (74, 34) state tensors."""

    def __init__(
        self,
        in_channels: int = 74,
        action_dim: int = 82,
        hidden_channels: int = 64,
        max_delta: float = 0.25,
    ) -> None:
        super().__init__()
        self.max_delta = max_delta
        self.encoder = nn.Sequential(
            nn.Conv1d(in_channels, hidden_channels, kernel_size=3, padding=1),
            nn.BatchNorm1d(hidden_channels),
            nn.SiLU(),
            nn.Conv1d(hidden_channels, hidden_channels, kernel_size=3, padding=1),
            nn.SiLU(),
            nn.AdaptiveAvgPool1d(1),
            nn.Flatten(),
        )
        self.head = nn.Linear(hidden_channels, action_dim)
        # Zero-init so initial policy exactly reproduces frozen baseline
        nn.init.zeros_(self.head.weight)
        nn.init.zeros_(self.head.bias)

    def forward(self, state_tensor: torch.Tensor) -> torch.Tensor:
        h = self.encoder(state_tensor)
        return self.max_delta * torch.tanh(self.head(h))

    def combine(
        self,
        q_base: torch.Tensor,
        state_tensor: torch.Tensor,
    ) -> torch.Tensor:
        delta = self.forward(state_tensor)
        return (q_base + delta).clamp(0.0, 1.0)
