"""Inference device policy for optional torch nets (gracefully falls back to CPU string when torch is absent)."""

from __future__ import annotations

import os
from typing import Any, Optional

try:
    import torch
except ImportError:
    torch = None  # type: ignore[assignment]


def inference_device(explicit: Optional[str] = None) -> Any:
    choice = (explicit or os.environ.get("RIICHI_TORCH_DEVICE", "cpu")).strip().lower()
    if torch is None:
        return "cpu"
    if choice == "auto":
        choice = "cuda" if torch.cuda.is_available() else "cpu"
    if choice.startswith("cuda") and not torch.cuda.is_available():
        choice = "cpu"
    return torch.device(choice)
