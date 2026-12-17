"""Direct Director planning, sequential writing and local revision on one captured film."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from . import director
from .core import CLIP_FRAME_STEP, FPS, direct_prompt, validate_direct_prompt

if TYPE_CHECKING:
    from .director_task import DirectorTask
    from .workbench import Generation


def _object(**properties: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _array(items: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "array", "items": items}


def _schema(task: str, mode: str) -> Dict[str, Any]:
    """Describe only decisions a direct model can make. The host owns identities and locks."""
    text = {"type": "string"}
    version = {"type": "integer", "enum": [1]}
    segment = {
        "id": text,
        "intent": text,
        "opening": text,
        "closing": text,
        "seconds": {"type": "number"},
        "transition": {"type": "string", "enum": ["cut", "continuation"]},
        "overlap_frames": {"type": "integer"},
        "bindings": _array(_object(asset_id=text, role={"type": "string", "enum": list(director.ROLES)})),
        "skill": text,
        "skill_reason": text,
    }
    if task == "refine":
        return _object(version=version, segment=_object(**segment, prompt=text), suggestions=_array(text))
    if mode == "json_schema":
        # Strict schema mode cannot declare arbitrary property names for the requirement map.
        coverage = _array(_object(requirement=text, segment_ids=_array(text)))
    else:
        coverage = {"type": "object", "additionalProperties": _array(text)}
    return _object(version=version, outline=text, continuity=text, coverage=coverage, segments=_array(_object(**segment)))


def _decode(text: str, task: str, mode: str) -> Dict[str, Any]:
    """Require one completed, versioned response in the exact format requested."""
    if "ARISU_POLICY_REFUSAL" in text:
        raise ValueError("Request refused by Workbench policy.")
    if mode == "fenced_json":
        fence = re.fullmatch(r"\s*```json[ \t]*\r?\n([\s\S]*?)\r?\n```\s*", text)
        if not fence:
            raise ValueError("Director requires one complete JSON fence.")
        text = fence[1]
    if "```" in text:
        raise ValueError("Unexpected fence inside the Director response.")
    try:
        result = director.read_json(text, director.RESULT_LIMIT, "Director response")
    except ValueError:
        raise ValueError("Invalid Director JSON. Return a complete version 1 object within 256 KiB.") from None
    if task == "plan" and mode == "json_schema":
        rows = result.get("coverage")
        if not isinstance(rows, list) or len(rows) > 128:
            raise ValueError("Invalid Director requirement coverage.")
        coverage = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) != {"requirement", "segment_ids"} or not isinstance(row["requirement"], str):
                raise ValueError("Invalid Director coverage entry.")
            if row["requirement"] in coverage:
                raise ValueError("Duplicate Director coverage requirement.")
            coverage[row["requirement"]] = row["segment_ids"]
        result["coverage"] = coverage
    return result


def _check_designs(result: Dict[str, Any], task: DirectorTask, scope: Dict[str, Any]):
    """Reject forged host fields and sources outside the prepared inventory before normalization."""
    refining = task.task == "refine"
    rows = [result.get("segment")] if refining else result.get("segments")
    if not isinstance(rows, list) or not 1 <= len(rows) <= director.MAX_SEGMENTS:
        raise ValueError("The outline must contain 1 to 128 segments.")
    fields = director.SEGMENT_FIELDS - {"uid", "skill_locked"}
    if not refining:
        fields.remove("prompt")
    sources = {a["id"] for a in scope["library"]}
    writers = {entry["id"] for entry in scope["writing_skills"]}
    overrides = {}
    if refining:
        selected = next(row for row in scope["segments"] if row["id"] == scope["selected"])
        overrides = {binding["asset_id"]: binding for binding in selected["bindings"]}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) != fields or not isinstance(row["bindings"], list):
            raise ValueError(f"Segment {index} has missing or unexpected fields.")
        if not isinstance(row["skill"], str) or row["skill"] not in writers:
            raise ValueError(f"Segment {index} requires an eligible writing skill from the supplied catalog.")
        for binding in row["bindings"]:
            if (
                not isinstance(binding, dict)
                or set(binding) != {"asset_id", "role"}
                or not isinstance(binding["asset_id"], str)
                or binding["asset_id"] not in sources
            ):
                raise ValueError(f"Segment {index} requires a binding from the prepared library.")
            # A revision may change roles. It cannot widen a submitted crop or clip.
            original = overrides.get(binding["asset_id"], {})
            binding.update({k: v for k, v in original.items() if k in director.BINDING_FIELDS})


def _writer_context(context: Dict[str, Any], plan: Dict[str, Any], index: int, budget: int) -> Dict[str, Any]:
    """Give each writer its validated bindings in order and the adjacent story states."""
    task = context["director"]
    segments = plan["segments"]
    segment = segments[index]
    sources = {entry["id"]: entry for entry in task["library"]}
    references = {ref["id"]: ref for ref in context["references"]}
    library = []
    assets = []
    refs = []
    keyframes = {"first": None, "last": None}
    for binding in segment["bindings"]:
        source, role = binding["asset_id"], binding["role"]
        library.append(sources[source])
        pictures = [item for item in context["assets"] if item["role"] != "motion" and item["resource_id"] == source]
        if role in keyframes:
            if len(pictures) != 1:
                raise ValueError("A keyframe is unavailable. Prepare the film again.")
            keyframes[role] = {"asset_id": pictures[0]["id"], "resource_id": source}
            pictures = [{**pictures[0], "role": role + "_keyframe"}]
        else:
            refs.append(references[source])
        for picture in pictures:
            assets.append({**picture, "attachment_index": len(assets) + 1})

    previous = {key: segments[index - 1].get(key) for key in ("id", "closing", "prompt")} if index else None
    following = segments[index + 1]["opening"] if index + 1 < len(segments) else None
    film = task["film"]
    frames = director.segment_frames(segment["seconds"], film["min_seconds"], film["max_seconds"])
    overlap = segment["overlap_frames"]
    return {
        **context,
        "frame_count": frames,
        "duration_seconds": frames / FPS,
        "assets": assets,
        "references": refs,
        "keyframes": keyframes,
        "motion": {
            **context["motion"],
            "context_length": overlap,
            "audio_context_length": overlap + CLIP_FRAME_STEP if overlap else 0,
            "sample_duration_seconds": frames / FPS,
            "delivered_duration_seconds": (frames - CLIP_FRAME_STEP - overlap) / FPS,
        },
        "director": {
            **task,
            "task": "write",
            "writing_skills": [entry for entry in task["writing_skills"] if entry["id"] == segment["skill"]],
            "limits": {**task["limits"], "max_prompt_json_bytes": budget},
            "library": library,
            "selected": segment["id"],
            "segments": [{key: value for key, value in segment.items() if key != "uid"}],
            "previous": previous,
            "next_opening": following,
            "outline": plan["outline"],
            "continuity": plan["continuity"],
            "coverage": [req for req, positions in plan["coverage"].items() if segment["id"] in positions],
        },
    }


def _writer_result(text: str, prepared: Dict[str, Any], segment: Dict[str, Any], budget: int) -> Tuple[str, int]:
    """Validate a writer before its text can influence the next segment."""
    prompt = direct_prompt(text, segment["skill"])
    try:
        bindings = director.segment_bindings(prepared, segment)
        normalized = director.prompt_tags(prompt, segment["id"], bindings, prepared["film"]["frame_picture_tags"], stable=True)
    except ValueError:
        raise ValueError("Invalid segment tag. Use only Picture, Video and Audio tags for this segment's bindings.") from None
    validate_direct_prompt(normalized, segment["skill"])
    size = len(json.dumps(normalized, ensure_ascii=False).encode("utf-8")) - 2
    if size > budget:
        raise ValueError("The segment prompt exceeds the remaining film budget. Use a shorter prompt.")
    return normalized, size


def _finish(job: Generation, result: Dict[str, Any]) -> str:
    try:
        normalized = job.director.validated_result(result, job.roots)
    except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
        # Existing CLI errors may contain filenames or untrusted strings from a response.
        raise ValueError("Invalid Director draft. Check segment timing, neighboring overlaps, tags, bindings and writing skills.") from None
    if job.director.task == "refine":
        segment = normalized["segment"]
        validate_direct_prompt(segment["prompt"], segment["skill"])
    return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))


def generate(
    job: Generation,
    context: Dict[str, Any],
    invoke: Callable[..., Any],
    *,
    prepare_writers: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
) -> str:
    """Run Refine or one validated outline followed by its ordered writers.

    The shared job owns approval, reservation and retry of each invocation. A failed
    validation leaves the accepted prefix intact while the current call awaits retry.
    """
    task = job.director
    prepared = task.prepared_document or task.document
    scope = context["director"]
    mode = job.selection["generation"].get("structured_output", "fenced_json")
    schema = _schema(task.task, mode)
    if task.task == "refine":
        selected = next(row for row in scope["segments"] if row["id"] == scope["selected"])
        active = {binding["asset_id"] for binding in selected["bindings"]}
        scope = {**scope, "library": [a for a in scope["library"] if a["id"] in active]}

        def revision(text: str) -> str:
            result = _decode(text, "refine", mode)
            _check_designs(result, task, scope)
            segment = result["segment"]
            validate_direct_prompt(segment["prompt"], segment["skill"])
            return _finish(job, result)

        return invoke("refine", {**context, "director": scope}, revision, schema=schema)

    def outline(text: str) -> Tuple[Dict[str, Any], int]:
        result = _decode(text, "plan", mode)
        _check_designs(result, task, scope)
        try:
            plan, remaining = director.validate_outline(task.document, result, prepared["assets"])
            task.validate_writers(plan["segments"])
            return plan, remaining
        except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
            raise ValueError("Invalid outline. Check coverage, segment IDs, timing, role limits, writer locks and film size.") from None

    plan, remaining = invoke("plan", context, outline, schema=schema)
    count = len(plan["segments"])
    if prepare_writers is not None:
        prepare_writers([_writer_context(context, plan, index, remaining) for index in range(count)])
    for index, segment in enumerate(plan["segments"]):
        budget = remaining - (count - index - 1)
        inputs = _writer_context(context, plan, index, budget)

        def accept(text: str, segment: Dict[str, Any] = segment, budget: int = budget) -> Tuple[str, int]:
            return _writer_result(text, prepared, segment, budget)

        prompt, size = invoke("write", inputs, accept, segment_index=index + 1, segment_count=count)
        segment["prompt"] = prompt
        remaining -= size
    return _finish(job, plan)
