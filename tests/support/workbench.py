"""Complete, compact H3 drafts for Workbench provider fixtures."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any, Dict

import pytest

from src.arisu_nodes.minimax_h3.agent_instructions import ASSETS


def cli_image(directory: Path, patch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """Use the image compiler and inspection result without requiring a Docker daemon."""
    patch.syspath_prepend(str(ASSETS))
    prompts = importlib.import_module("prompts")
    patch.setattr(prompts, "COMPILED", directory / "compiled")
    prompts.build(ASSETS / "instructions", prompts.COMPILED)
    return {"image_id": "sha256:" + "a" * 64, "instructions": prompts.metadata()}


def h3_prompt(action: str, *, references: bool = True) -> str:
    """Wrap the scenario action in the selected built-in writer's H3 fields."""
    if references:
        start = "subject_definitions: N/A\nsummary: [reference generation] Daylight.\nretention_analysis: N/A\ndetailed_description:"
    else:
        start = "integrated_multimodal_description:"
    return f"{start} [Shot 1] {action}\noverall_soundscape: Wind.\nnon_diegetic_music: N/A"
