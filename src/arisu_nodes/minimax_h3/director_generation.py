"""Orchestrate one director and independent, sequential writers on a captured film."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from . import director
from .core import AGENT_IDS, CLIP_FRAME_STEP, FPS, validate_writer_prompt, writer_prompt

if TYPE_CHECKING:
    from .director_task import DirectorTask
    from .workbench import Generation


class InvalidBinding(ValueError):
    """A director binding needs correction before a writer can use it."""


def _object(**properties: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _array(items: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "array", "items": items}


def _schema(task: str, mode: str) -> Dict[str, Any]:
    """The director designs the segments. Only the assigned writer produces prose."""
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
        return _object(version=version, segment=_object(**segment), suggestions=_array(text))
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
    if len(text) > director.RESULT_LIMIT + 32:
        raise ValueError("Director output exceeds the 256 KiB budget.")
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


def _check_designs(result: Dict[str, Any], task: DirectorTask, scope: Dict[str, Any], resolve: Callable[[str], str], *, cli: bool):
    """Reject forged host fields and sources outside the prepared inventory before normalization."""
    refining = task.task == "refine"
    rows = [result.get("segment")] if refining else result.get("segments")
    if not isinstance(rows, list) or not 1 <= len(rows) <= director.MAX_SEGMENTS:
        raise ValueError("The outline must contain 1 to 128 segments.")
    fields = director.SEGMENT_FIELDS - {"uid", "skill_locked", "prompt"}
    sources = {a["id"]: a for a in scope["library"]}
    writers = {entry["id"] for entry in scope["writing_skills"]}
    overrides = {}
    if refining:
        selected = next(row for row in scope["segments"] if row["id"] == scope["selected"])
        overrides = {binding["asset_id"]: binding for binding in selected["bindings"]}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) != fields or not isinstance(row["bindings"], list):
            raise ValueError(f"Segment {index} has missing or unexpected fields.")
        if not isinstance(row["id"], str) or not director.ID.fullmatch(row["id"]):
            raise ValueError(f"Segment {index} requires a valid ID.")
        if not isinstance(row["skill"], str) or row["skill"] not in writers:
            raise ValueError(f"Segment {index} requires an eligible writing skill from the supplied catalog.")
        for position, binding in enumerate(row["bindings"], 1):
            if not isinstance(binding, dict) or not isinstance(binding.get("asset_id"), str) or not binding["asset_id"]:
                raise InvalidBinding(f"Segment {index}, binding {position} requires a library asset ID.")
            try:
                source = resolve(binding["asset_id"])
                if set(binding) != {"asset_id", "role"} or source not in sources:
                    raise ValueError(f"asset {source} must use its prepared selection.")
            except ValueError as error:
                if cli:
                    raise InvalidBinding(f"Segment {row['id']}: {error}") from error
                # Resolver diagnostics can include a filename or untrusted provider text.
                raise InvalidBinding(f"Segment {index}, binding {position} must specify only a prepared library ID and role.") from None
            binding["asset_id"] = source
            # A revision may change roles. It cannot widen a submitted crop or clip.
            original = overrides.get(source, {})
            binding.update({k: v for k, v in original.items() if k in director.BINDING_FIELDS})
            if "include_audio" in binding:
                binding["include_audio"] = sources[source].get("include_audio", False)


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
        item = sources[source]
        library.append(item)
        pictures = [asset for asset in context["assets"] if asset["role"] != "motion" and asset["resource_id"] == source]
        # A revision may reassign a keyframe to an image reference or vice versa.
        if item["kind"] == "image":
            if len(pictures) != 1:
                raise ValueError("A bound image is unavailable. Prepare the film again.")
            picture = pictures[0]
            if role in keyframes:
                keyframes[role] = {"asset_id": picture["id"], "resource_id": source}
                pictures = [{**picture, "role": role + "_keyframe"}]
            else:
                pictures = [{**picture, "role": "reference"}]
                refs.append(
                    {"kind": "image", "id": source, "note": picture["note"], "inspect": {"type": "image", "asset_ids": [picture["id"]]}}
                )
        else:
            refs.append(references[source])
        assets.extend(pictures)
    overlap = segment["overlap_frames"]
    if overlap:
        assets.extend(asset for asset in context["assets"] if asset["role"] == "motion")
    assets = [{**picture, "attachment_index": i} for i, picture in enumerate(assets, 1)]

    previous = {key: segments[index - 1].get(key) for key in ("id", "closing", "prompt")} if index else None
    following = segments[index + 1]["opening"] if index + 1 < len(segments) else None
    film = task["film"]
    frames = director.segment_frames(segment["seconds"], film["min_seconds"], film["max_seconds"])
    return {
        **context,
        "frame_count": frames,
        "duration_seconds": frames / FPS,
        "assets": assets,
        "references": refs,
        "keyframes": keyframes,
        "motion": {
            **context["motion"],
            "present": bool(overlap and context["motion"]["present"]),
            "stills": context["motion"]["stills"] if overlap else [],
            "context_length": overlap,
            "audio_context_length": overlap + CLIP_FRAME_STEP if overlap else 0,
            "sample_duration_seconds": frames / FPS,
            "delivered_duration_seconds": (frames - CLIP_FRAME_STEP - overlap) / FPS,
        },
        "director": {
            **task,
            "task": "write",
            **({"original_prompt": task["segments"][index]["prompt"]} if task["task"] == "refine" else {}),
            "writing_skills": [entry for entry in task["writing_skills"] if entry["id"] == segment["skill"]],
            "limits": {**task["limits"], "max_prompt_json_bytes": budget},
            "library": library,
            "selected": segment["id"],
            "segments": [{key: value for key, value in segment.items() if key != "uid"}],
            "previous": previous,
            "next_opening": following,
            "outline": plan["outline"],
            "continuity": plan["continuity"],
            "coverage": [req for req, positions in plan["coverage"].items() if isinstance(positions, list) and segment["id"] in positions],
        },
    }


def _writer_result(
    text: str, prepared: Dict[str, Any], segment: Dict[str, Any], budget: int, resolve: Callable[[str], str]
) -> Tuple[str, int]:
    """Validate a writer before its text can influence the next segment."""
    prompt = writer_prompt(text, segment["skill"])
    try:
        prompt = director.TAG.sub(lambda m: f"<{m[1]}:{resolve(m[3])}>" if m[3] else m[0], prompt)
        bindings = director.segment_bindings(prepared, segment)
        normalized = director.prompt_tags(prompt, segment["id"], bindings, prepared["film"]["frame_picture_tags"], stable=True)
    except ValueError:
        raise ValueError("Invalid segment tag. Use only Picture, Video and Audio tags for this segment's bindings.") from None
    validate_writer_prompt(normalized, segment["skill"])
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
    return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))


def generate(
    job: Generation,
    context: Dict[str, Any],
    invoke: Callable[..., Any],
    *,
    prepare_writers: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
) -> str:
    """Validate a director's design before dispatching one fresh writer per changed segment."""
    task = job.director
    prepared = task.prepared_document or task.document
    scope = context["director"]
    refining = task.task == "refine"
    cli = job.options["agent"] in AGENT_IDS
    mode = job.selection.get("generation", {}).get("structured_output", "fenced_json")
    schema = _schema(task.task, mode)
    if refining:
        index = next(i for i, row in enumerate(scope["segments"]) if row["id"] == scope["selected"])
        active = {binding["asset_id"] for binding in scope["segments"][index]["bindings"]}
        scope = {**scope, "library": [a for a in scope["library"] if a["id"] in active]}
        context = {**context, "director": scope}

    def resolver(images: List[Dict[str, Any]]) -> Callable[[str], str]:
        # Only attachments sent in this call can identify a source. Predecessor stills are context only.
        aliases = {a["id"]: a["resource_id"] for a in images if a["role"] != "motion"}
        return director.draft_asset_resolver(prepared["assets"], aliases)

    def design(text: str, images: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], int]:
        result = _decode(text, task.task, mode)
        _check_designs(result, task, scope, resolver(images), cli=cli)
        try:
            proposal, remaining = director.validate_outline(task.document, task.task, result, prepared["assets"])
            task.validate_writers([proposal["segment"]] if refining else proposal["segments"])
            return proposal, remaining
        except (TypeError, ValueError, KeyError, OverflowError, RecursionError) as error:
            if cli and isinstance(error, ValueError):
                raise
            raise ValueError("Invalid design. Check coverage, segment IDs, timing, role limits, writer locks and film size.") from None

    proposal, remaining = invoke(task.task, context, design, schema=schema)
    if refining:
        segments = list(scope["segments"])
        segments[index] = proposal["segment"]
        plan = {**scope, "segments": segments}
        indices = [index]
    else:
        plan = proposal
        indices = list(range(len(plan["segments"])))
    count = len(indices)
    if prepare_writers is not None:
        prepare_writers([_writer_context(context, plan, i, remaining) for i in indices])
    for position, i in enumerate(indices, 1):
        segment = plan["segments"][i]
        budget = remaining - (count - position)
        inputs = _writer_context(context, plan, i, budget)

        def accept(text: str, images: List[Dict[str, Any]], segment: Dict[str, Any] = segment, budget: int = budget) -> Tuple[str, int]:
            return _writer_result(text, prepared, segment, budget, resolver(images))

        prompt, size = invoke("write", inputs, accept, segment_index=position, segment_count=count)
        segment["prompt"] = prompt
        remaining -= size
    return _finish(job, proposal)
