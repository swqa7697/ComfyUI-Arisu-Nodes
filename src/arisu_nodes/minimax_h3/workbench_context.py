"""Fixed CPU-only evaluation of Workbench description and scalar dependencies."""

from __future__ import annotations

from typing import Any, Dict, Tuple

from ..common.core import join_path
from .core import ASPECT_RATIO_LABELS, VIDEO_SETTINGS_IDS, video_settings_outputs
from .media import build_bundle


def context_inputs(
    graph: Dict[str, Any],
    node_id: str,
    roots: Dict[str, str],
    names: Tuple[str, ...] = ("video_settings", "resources"),
    *,
    defer_audio: bool = False,
) -> Dict[str, Any]:
    """Resolve only supported descriptions and scalars, never arbitrary node code."""
    memo: Dict[str, Tuple[Any, ...]] = {}
    visiting = set()

    def resolve(value: Any) -> Any:
        if not isinstance(value, list):
            return value
        if len(value) != 2 or not isinstance(value[0], str) or type(value[1]) is not int or value[1] < 0:
            raise ValueError("invalid context link")
        key, slot = value
        if key in visiting or key not in graph:
            raise ValueError("cyclic or missing context dependency")
        if key not in memo:
            visiting.add(key)
            entry = graph[key]
            kind = entry["class_type"]
            inputs = {name: resolve(item) for name, item in entry["inputs"].items()}
            if kind in ("PrimitiveNode", "PrimitiveBoolean", "PrimitiveInt", "PrimitiveFloat", "PrimitiveString"):
                if "value" not in inputs:
                    raise ValueError("missing primitive value")
                result = (inputs["value"],)
            elif kind == "Reroute":
                if len(inputs) != 1:
                    raise ValueError("invalid context reroute")
                result = tuple(inputs.values())
            elif kind == "StringConcatenate":
                result = (inputs.get("delimiter", "").join((inputs["string_a"], inputs["string_b"])),)
            elif kind == "ArisuPathBuilder":
                result = (join_path([inputs.get("segment_" + str(i), "") for i in range(1, 17)]),)
            elif kind in VIDEO_SETTINGS_IDS:
                result = video_settings_outputs(kind, inputs)
            elif kind == "ArisuMiniMaxH3ResourceStudio":
                if inputs["aspect_ratio"] not in ASPECT_RATIO_LABELS:
                    raise ValueError("invalid resource aspect ratio")
                result = (build_bundle(roots, inputs["resources_json"], inputs["aspect_ratio"], defer_audio=defer_audio),)
            else:
                raise ValueError("unsupported CPU context dependency")
            if any(isinstance(item, str) and len(item) > 1024 * 1024 for item in result):
                raise ValueError("context text is too large")
            memo[key] = result
            visiting.remove(key)
        if slot >= len(memo[key]):
            raise ValueError("invalid context output slot")
        return memo[key][slot]

    return {name: resolve(value) for name, value in graph[node_id]["inputs"].items() if name in names}
