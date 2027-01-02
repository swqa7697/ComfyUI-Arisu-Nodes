"""Project a bounded revision onto the submitted film without accepting structural changes."""

from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple

from . import director


def object_schema(**properties: Dict[str, Any]) -> Dict[str, Any]:
    """Require exactly the named properties, including for strict JSON providers."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def array_schema(items: Dict[str, Any]) -> Dict[str, Any]:
    """Describe a list of uniform rows."""
    return {"type": "array", "items": items}


TEXT = {"type": "string"}
VERSION = {"type": "integer", "enum": [1]}
SUGGESTIONS = array_schema(
    object_schema(
        segment_id=TEXT,
        category=TEXT,
        priority={"type": "string", "enum": ["required", "recommended", "optional"]},
        reason=TEXT,
        instruction=TEXT,
        preserve=array_schema(TEXT),
    )
)
COVERAGE = array_schema(object_schema(requirement=TEXT, segment_ids=array_schema(TEXT)))
REVIEW = object_schema(
    version=VERSION,
    checks=array_schema(
        object_schema(
            requirement=TEXT,
            segment_ids=array_schema(TEXT),
            status={"type": "string", "enum": ["pass", "warning", "conflict"]},
            detail=TEXT,
        )
    ),
    corrections=SUGGESTIONS,
    suggestions=SUGGESTIONS,
)


def revision_schema(direction: bool, entire: bool) -> Dict[str, Any]:
    """The director supplies instructions, never the locked fields or final prose."""
    fields = {"id": TEXT, "instruction": TEXT}
    if direction:
        fields.update(intent=TEXT, opening=TEXT, closing=TEXT)
    schema = {
        "version": VERSION,
        "global_rules": TEXT,
        "preserve": TEXT,
        "continuity": TEXT,
        "coverage": COVERAGE,
        "boundaries": TEXT,
        "conflicts": array_schema(TEXT),
        "segments": array_schema(object_schema(**fields)),
        "suggestions": SUGGESTIONS,
    }
    if entire and direction:
        schema["film_changes"] = object_schema(outline=TEXT, continuity=TEXT, coverage=COVERAGE)
    return object_schema(**schema)


def _shape(value: Any, schema: Dict[str, Any]):
    """Enforce the same closed objects and enums for fenced, JSON and structured output."""
    kind = schema["type"]
    if kind == "object":
        fields = schema["properties"]
        if not isinstance(value, dict) or set(value) != set(fields):
            raise ValueError("Missing or unexpected revision fields.")
        for key, field in fields.items():
            _shape(value[key], field)
    elif kind == "array":
        if not isinstance(value, list) or len(value) > director.MAX_SEGMENTS:
            raise ValueError("Invalid revision list.")
        for row in value:
            _shape(row, schema["items"])
    elif kind == "string" and (not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > 32768):
        raise ValueError("Invalid revision text.")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError("Unknown revision value.")


def coverage_map(rows: Any) -> Dict[str, List[str]]:
    """Reject duplicate requirements before converting the strict schema into a film map."""
    if not isinstance(rows, list) or len(rows) > 128:
        raise ValueError("Invalid Director requirement coverage.")
    coverage = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"requirement", "segment_ids"} or not isinstance(row["requirement"], str):
            raise ValueError("Invalid Director coverage entry.")
        if row["requirement"] in coverage:
            raise ValueError("Duplicate Director coverage requirement.")
        coverage[row["requirement"]] = row["segment_ids"]
    return coverage


def revision_plan(
    raw: Dict[str, Any], schema: Dict[str, Any], doc: Dict[str, Any], targets: List[str]
) -> Tuple[Dict[str, Any], Dict[str, Any], int]:
    """Create the writable copy in timeline order. Preserve every non-target field by construction."""
    _shape(raw, schema)
    selected = set(targets)
    ids = {s["id"] for s in doc["segments"]}
    director.validate_suggestions(raw["suggestions"], ids - selected)
    if [s["id"] for s in raw["segments"]] != targets:
        raise ValueError("List exactly the requested segments in playback order.")
    coverage = coverage_map(raw["coverage"])
    director.validate_coverage(coverage, selected)
    if {key for keys in coverage.values() for key in keys} != selected:
        raise ValueError("Assign a revision or preservation requirement to every target.")
    instructions = {s["id"]: s for s in raw["segments"]}
    plan = {k: v for k, v in raw.items() if k not in ("version", "suggestions", "film_changes")}
    changes = []
    segments = []
    for original in doc["segments"]:
        key = original["id"]
        if key not in selected:
            segments.append(original)
            continue
        row = {k: v for k, v in original.items() if k != "prompt"}
        for field, value in instructions[key].items():
            if len(value) > 4096:
                raise ValueError("Keep segment direction and instructions within 4096 characters each.")
            if field in ("intent", "opening", "closing"):
                row[field] = value
        segments.append(row)
        changes.append(row)
    candidate = {**doc, "segments": segments}
    result = {"version": 1, "changes": changes, "plan": plan, "suggestions": raw["suggestions"], "review": None}
    if "film_changes" in raw:
        film = raw["film_changes"]
        updated = {**film, "coverage": coverage_map(film["coverage"])}
        director.validate_coverage(updated["coverage"], ids)
        result["film_changes"] = updated
        candidate.update(updated)
    return result, candidate, director.prompt_budget(result, candidate, len(changes))


def review_context(context: Dict[str, Any], result: Dict[str, Any], candidate: Dict[str, Any], targets: List[str]) -> Dict[str, Any]:
    """Share one plan. Include both sides of every join when the full comparison needs several requests."""
    scope = context["director"]
    grouped = targets != scope["targets"]
    # Suggestions exclude the entire revision, even when this call checks only one group.
    revision_targets = set(scope["targets"])
    original = scope["segments"]
    plan = result["plan"]
    segments = [{k: v for k, v in s.items() if k != "uid"} for s in candidate["segments"]]
    if grouped:
        # Keep all direction. Drop only distant prose outside this group and its two boundary segments.
        indices = [i for i, s in enumerate(original) if s["id"] in targets]
        for i, s in enumerate(segments):
            if i < indices[0] - 1 or i > indices[-1] + 1:
                del s["prompt"]
        coverage = []
        for entry in plan["coverage"]:
            assigned = [key for key in entry["segment_ids"] if key in targets]
            if assigned:
                coverage.append({**entry, "segment_ids": assigned})
        plan = {**plan, "coverage": coverage, "segments": [row for row in plan["segments"] if row["id"] in targets]}
    selections = {key: scope["selections"][key] for key in targets}
    active = {alias for group in selections.values() for alias in group.values()}
    revised = {
        **scope,
        "task": "review",
        "revision_plan": plan,
        **result.get("film_changes", {}),
        "segments": segments,
        "targets": targets,
        "suggestion_targets": [s["id"] for s in original if s["id"] not in revision_targets],
        "grouped": grouped,
        "selections": selections,
        "library": [a for a in scope["library"] if a["id"] in active],
        "original_prompts": [{"id": s["id"], "prompt": s["prompt"]} for s in original if s["id"] in targets],
    }
    assets = [a for a in context["assets"] if a["resource_id"] in active]
    return {
        **context,
        "director": revised,
        "assets": [{**a, "attachment_index": i} for i, a in enumerate(assets, 1)],
        "references": [r for r in context["references"] if r["id"] in active],
    }


def reviewed(raw: Dict[str, Any], result: Dict[str, Any], candidate: Dict[str, Any], scope: Dict[str, Any]) -> Dict[str, Any]:
    """Require evidence for every assigned requirement, keeping follow-ups outside the correction scope."""
    _shape(raw, REVIEW)
    targets = {s["id"] for s in result["changes"]}
    ids = {s["id"] for s in candidate["segments"]}
    director.validate_suggestions(raw["corrections"], set(scope["targets"]))
    director.validate_suggestions(raw["suggestions"], ids - targets)
    checked: Dict[str, Set[str]] = {}
    if not raw["checks"]:
        raise ValueError("Check the revision and its boundaries.")
    for row in raw["checks"]:
        director.validate_coverage({row["requirement"]: row["segment_ids"]}, ids)
        checked.setdefault(row["requirement"], set()).update(row["segment_ids"])
    for rule in scope["revision_plan"]["coverage"]:
        if not set(rule["segment_ids"]).issubset(checked.get(rule["requirement"], set())):
            raise ValueError("Review every assigned requirement and segment.")
    suggestions = list(result["suggestions"])
    for suggestion in raw["suggestions"]:
        if suggestion not in suggestions:
            suggestions.append(suggestion)
    director.validate_suggestions(suggestions, ids - targets)
    previous = result["review"] or {}
    review = {key: previous.get(key, []) + raw[key] for key in ("checks", "corrections")}
    director.validate_suggestions(review["corrections"], targets)
    reviewed_result = {**result, "suggestions": suggestions, "review": review}
    director.prompt_budget(reviewed_result, candidate, 0)
    return reviewed_result
