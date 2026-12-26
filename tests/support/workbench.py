"""Complete, compact H3 drafts for Workbench provider fixtures."""

from __future__ import annotations


def h3_prompt(action: str, *, references: bool = True) -> str:
    """Wrap the scenario action in the selected built-in writer's H3 fields."""
    if references:
        start = "subject_definitions: N/A\nsummary: [reference generation] Daylight.\nretention_analysis: N/A\ndetailed_description:"
    else:
        start = "integrated_multimodal_description:"
    return f"{start} [Shot 1] {action}\noverall_soundscape: Wind.\nnon_diegetic_music: N/A"
