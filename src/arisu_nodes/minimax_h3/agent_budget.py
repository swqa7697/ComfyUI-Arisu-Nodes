"""Pure sampling and cost estimates for a single direct generation stage."""

from __future__ import annotations

import heapq
from decimal import Decimal
from typing import Any, Dict, List, Tuple


class InputBudgetExceeded(ValueError):
    """An assignment cannot fit its input limits before dispatch."""


def retained(assets: List[Dict[str, Any]], slots: int) -> List[Dict[str, Any]]:
    """Keep independent images, motion end and video endpoints before filling gaps."""
    if len(assets) <= slots:
        return assets
    selected = set()
    series: Dict[Tuple[str, str], List[int]] = {}
    for i, row in enumerate(assets):
        if row["role"] in ("motion", "reference_video_frame"):
            series.setdefault((row["role"], row["resource_id"]), []).append(i)
        else:
            selected.add(i)
    motion = []
    for (role, _), indices in series.items():
        selected.add(indices[-1])
        if role == "motion":
            motion = indices
        else:
            selected.add(indices[0])
    if len(selected) > slots:
        raise InputBudgetExceeded(
            f"At least {len(selected)} images are required. This model allows {slots}. Choose a different model or adjust the sources."
        )
    if motion and len(selected) < slots:
        selected.add(motion[0])
    gaps = []

    def gap(order: int, indices: List[int]):
        if len(indices) > 2:
            start, end = (assets[i]["timestamp"] for i in (indices[0], indices[-1]))
            heapq.heappush(gaps, (start - end, order, start, indices))

    for order, indices in enumerate(series.values()):
        gap(order, indices)
    while gaps and len(selected) < slots:
        negative, order, start, indices = heapq.heappop(gaps)
        mid = start - negative / 2
        pick = min(range(1, len(indices) - 1), key=lambda pos: abs(assets[indices[pos]]["timestamp"] - mid))
        selected.add(indices[pick])
        gap(order, indices[: pick + 1])
        gap(order, indices[pick:])
    return [item for i, item in enumerate(assets) if i in selected]


def token_estimate(text_bytes: int, images: int, window: int, reserve: int) -> int:
    """Allow for chat framing and unknown visual tokenization. Native checks tokenized input again."""
    # Approximate only. No model-specific tokenizer or patch geometry is assumed.
    estimate = (text_bytes + 2) // 3 + images * 1024 + 256
    if estimate + reserve > window:
        raise InputBudgetExceeded(
            f"Estimated input ({estimate}) plus reserved output ({reserve}) exceeds the {window}-token window. Reduce samples or choose a larger context."
        )
    return estimate


def amount(prices: Dict[str, Any], inputs: int, outputs: int) -> str:
    """Apply the profile's per-million rates without binary floating-point rounding."""
    value = Decimal(prices["input_per_million"]) * inputs + Decimal(prices["output_per_million"]) * outputs
    return format(value / 1_000_000, "f")
