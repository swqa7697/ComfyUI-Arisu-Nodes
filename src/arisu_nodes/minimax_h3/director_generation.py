"""Orchestrate one director and independent, sequential writers on a captured film."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from . import director, director_revision
from .agent_budget import InputBudgetExceeded
from .core import AGENT_IDS, CLIP_FRAME_STEP, FPS, ResourceBundle, validate_writer_prompt, writer_prompt
from .director_revision import array_schema, object_schema

if TYPE_CHECKING:
    from .director_task import DirectorTask
    from .workbench import Generation


class InvalidBinding(ValueError):
    """A director binding needs correction before a writer can use it."""


def output_mode(job: Generation) -> str:
    """Only the active API profile can select an unfenced Director protocol."""
    if job.options["agent"] != "api":
        return "fenced_json"
    mode = job.selection["generation"]["structured_output"]
    if mode not in ("fenced_json", "json_schema", "json_object"):
        raise ValueError("Invalid Director response format.")
    return mode


def response_schema(task: str, mode: str, scope: Dict[str, Any]) -> Dict[str, Any]:
    """Select the closed response contract for this Director assignment."""
    if task == "review":
        return director_revision.REVIEW
    if task == "revise":
        return director_revision.revision_schema(scope["mode"] == "direction", len(scope["targets"]) == len(scope["segments"]))
    if task not in ("plan", "refine"):
        raise ValueError("Unknown Director task.")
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
        "bindings": array_schema(object_schema(asset_id=text, role={"type": "string", "enum": list(director.ROLES)})),
        "skill": text,
        "skill_reason": text,
    }
    if task == "refine":
        return object_schema(version=version, segment=object_schema(**segment), suggestions=director_revision.SUGGESTIONS)
    if mode == "json_schema":
        # Strict schema mode cannot declare arbitrary property names for the requirement map.
        coverage = director_revision.COVERAGE
    else:
        coverage = {"type": "object", "additionalProperties": array_schema(text)}
    return object_schema(version=version, outline=text, continuity=text, coverage=coverage, segments=array_schema(object_schema(**segment)))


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
        result["coverage"] = director_revision.coverage_map(result.get("coverage"))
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
    selections = task.get("selections", {}).get(segment["id"], {})
    references = {ref["id"]: ref for ref in context["references"]}
    library = []
    assets = []
    refs = []
    keyframes = {"first": None, "last": None}
    for binding in segment["bindings"]:
        source, role = binding["asset_id"], binding["role"]
        alias = selections.get(source, source)
        item = {**sources[alias], "id": source}
        library.append(item)
        pictures = [
            {**asset, "resource_id": source} for asset in context["assets"] if asset["role"] != "motion" and asset["resource_id"] == alias
        ]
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
            refs.append({**references[alias], "id": source})
        assets.extend(pictures)
    overlap = segment["overlap_frames"]
    motion = [a for a in context["assets"] if overlap and a["role"] == "motion" and (not a.get("target") or a["target"] == segment["id"])]
    assets.extend(motion)
    assets = [{**picture, "attachment_index": i} for i, picture in enumerate(assets, 1)]

    previous = {key: segments[index - 1].get(key) for key in ("id", "closing", "prompt")} if index else None
    following = segments[index + 1]["opening"] if index + 1 < len(segments) else None
    if task["task"] == "revise":
        # Each writer sees the common rules plus only its own assigned delta and selection.
        revision = task["revision_plan"]
        task = {k: v for k, v in task.items() if k != "selections"}
        task["suggestions"] = [row for row in task["suggestions"] if row["segment_id"] == segment["id"]]
        task["revision_plan"] = {**revision, "segments": [s for s in revision["segments"] if s["id"] == segment["id"]]}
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
            "present": bool(motion),
            "stills": [{"asset_id": a["id"], "timestamp": a.get("timestamp")} for a in motion],
            "context_length": overlap,
            "audio_context_length": overlap + CLIP_FRAME_STEP if overlap else 0,
            "sample_duration_seconds": frames / FPS,
            "delivered_duration_seconds": (frames - CLIP_FRAME_STEP - overlap) / FPS,
        },
        "director": {
            **task,
            "task": "write",
            **({"original_prompt": task["segments"][index]["prompt"]} if task["task"] in ("refine", "revise") else {}),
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
    text: str,
    prepared: Dict[str, Any],
    segment: Dict[str, Any],
    budget: int,
    resolve: Callable[[str], str],
    active: Optional[ResourceBundle],
) -> Tuple[str, int]:
    """Validate a writer before its text can influence the next segment."""
    prompt = writer_prompt(text, segment["skill"])
    try:
        prompt = director.TAG.sub(lambda m: f"<{m[1]}:{resolve(m[3])}>" if m[3] else m[0], prompt)
        # A video requested with sound can have no audio stream. Number only effective audio slots.
        bindings = active or director.segment_bindings(prepared, segment)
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
    batch = task.task == "revise"
    cli = job.options["agent"] in AGENT_IDS
    mode = output_mode(job)
    schema = response_schema(task.task, mode, scope)
    if batch:
        # A film has no single predecessor. Only its matching continuation writer may see each verified tail.
        design_context = {
            **context,
            "assets": [a for a in context["assets"] if a["role"] != "motion"],
            "motion": {**context["motion"], "present": False, "stills": []},
        }
    else:
        design_context = context
    if refining:
        index = next(i for i, row in enumerate(scope["segments"]) if row["id"] == scope["selected"])
        active = {binding["asset_id"] for binding in scope["segments"][index]["bindings"]}
        scope = {**scope, "library": [a for a in scope["library"] if a["id"] in active]}
        context = design_context = {**context, "director": scope}

    def resolver(images: List[Dict[str, Any]]) -> Callable[[str], str]:
        # Only attachments sent in this call can identify a source. Predecessor stills are context only.
        aliases = {a["id"]: a["resource_id"] for a in images if a["role"] != "motion"}
        return director.draft_asset_resolver(prepared["assets"], aliases)

    def design(text: str, images: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, Any], int]:
        result = _decode(text, task.task, mode)
        if batch:
            proposal, candidate, remaining = director_revision.revision_plan(result, schema, task.document, task.targets)
            task.validate_writers(proposal["changes"])
            return proposal, candidate, remaining
        _check_designs(result, task, scope, resolver(images), cli=cli)
        try:
            proposal, remaining = director.validate_outline(task.document, task.task, result, prepared["assets"])
            task.validate_writers([proposal["segment"]] if refining else proposal["segments"])
            return proposal, proposal, remaining
        except (TypeError, ValueError, KeyError, OverflowError, RecursionError) as error:
            if cli and isinstance(error, ValueError):
                raise
            raise ValueError("Invalid design. Check coverage, segment IDs, timing, role limits, writer locks and film size.") from None

    proposal, plan, remaining = invoke(task.task, design_context, design, schema=schema)
    if batch:
        indices = [i for i, s in enumerate(plan["segments"]) if s["id"] in task.targets]
        context = {**context, "director": {**scope, "revision_plan": proposal["plan"]}}
    elif refining:
        segments = list(scope["segments"])
        segments[index] = proposal["segment"]
        plan = {**scope, "segments": segments}
        indices = [index]
    else:
        indices = list(range(len(plan["segments"])))
    count = len(indices)
    if prepare_writers is not None:
        prepare_writers([_writer_context(context, plan, i, remaining) for i in indices])
    for position, i in enumerate(indices, 1):
        segment = plan["segments"][i]
        budget = remaining - (count - position)
        inputs = _writer_context(context, plan, i, budget)

        def accept(text: str, images: List[Dict[str, Any]], segment: Dict[str, Any] = segment, budget: int = budget) -> Tuple[str, int]:
            return _writer_result(text, prepared, segment, budget, resolver(images), task.bindings.get(segment["id"]))

        prompt, size = invoke("write", inputs, accept, segment_index=position, segment_count=count)
        segment["prompt"] = prompt
        remaining -= size
    if batch:
        director.prompt_budget(proposal, plan, 0)
        if task.check:
            proposal = _review(design_context, proposal, plan, mode, invoke, task.targets)
    return _finish(job, proposal)


def _review(
    context: Dict[str, Any], proposal: Dict[str, Any], plan: Dict[str, Any], mode: str, invoke: Callable[..., Any], targets: List[str]
) -> Dict[str, Any]:
    """Split only on input budget failure. Grouped checks still need approval and share the job deadline."""
    inputs = director_revision.review_context(context, proposal, plan, targets)

    def accept(text: str, images: List[Dict[str, Any]]) -> Dict[str, Any]:
        return director_revision.reviewed(_decode(text, "review", mode), proposal, plan, inputs["director"])

    try:
        return invoke("review", inputs, accept, schema=director_revision.REVIEW)
    except InputBudgetExceeded:
        if len(targets) == 1:
            raise
    middle = len(targets) // 2
    first = _review(context, proposal, plan, mode, invoke, targets[:middle])
    return _review(context, first, plan, mode, invoke, targets[middle:])
