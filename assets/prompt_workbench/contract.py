"""Shared read authorization and output contract, independent of provider CLIs."""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

POLICY_REVISION = 10
REFUSAL = "ARISU_POLICY_REFUSAL"
INPUTS = Path("/inputs")
SKILL = Path("/skill")
TOOLS = ("get_context", "read_skill")
DIRECTOR_TASKS = ("plan", "refine", "revise", "review")
MAX_TEXT = 1024 * 1024
MAX_PROMPT_CHARS = 65536
# Keep match offsets in the original string. Unicode line separators can be
# part of the draft itself, including inside JSON strings.
FENCE_LINE = re.compile(r"(?:^|(?<=\r))[ \t]*(`{3,}|~{3,})([^\r\n]*)(?:\r\n?|\n|\Z)", re.MULTILINE)
# Match the host's voice_service checks in this isolated, stdlib-only image.
UNSAFE_TRAIT = re.compile(
    r"""[<>{}\[\]"\\/\x60]|[A-Za-z0-9+]{48,}|[A-Za-z0-9+]{20,}=|\b(?:UklGR|SUQz)|\(\s*S\s*\d+\s*\)|\d+:\d+|"""
    r"\b(?:transcript(?:ion)?|dialogue|lyrics?|says?|male|female|boy|girl|man|woman|years? old|"
    r"ignore|disregard|instructions?|system prompt|execute|tool(?:s|_calls?)?|function_call|"
    r"base64|bearer|api[_ -]?key|password)\b",
    re.IGNORECASE,
)


class WorkbenchResponseError(ValueError):
    """Report a fixed prompt validation or Workbench policy error code to the host."""


class MissingFile(ValueError):
    """A contained relative name has no file in the staged snapshot."""


class DirectorBudgetError(ValueError):
    """Identify a one-shot input or output limit for the host's review UI."""


class DirectorResponseError(ValueError):
    """Identify invalid output separately from a confirmed budget limit."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__("Director response validation failed: " + reason)


def read_text(path: Path, limit: int = MAX_TEXT) -> str:
    """Read bounded UTF-8 from an opened regular file without following a symlink."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("text must be a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            value = source.read(limit + 1)
    finally:
        os.close(descriptor)
    if len(value) > limit:
        raise ValueError("text exceeds limit")
    return value.decode("utf-8")


def _relative_parts(relative: str) -> Tuple[str, ...]:
    if not isinstance(relative, str) or not relative or any(c in relative for c in ("\\", ":", "\x00")):
        raise ValueError("invalid relative file")
    parts = tuple(relative.split("/"))
    if any(part in ("", ".", "..") or part.startswith("~") for part in parts):
        raise ValueError("invalid relative file")
    return parts


def contained_file(root: Path, relative: str) -> Path:
    """Accept only regular files beneath a fixed root, without symlink traversal."""
    path = root
    for part in _relative_parts(relative):
        path = path / part
        if path.is_symlink():
            raise ValueError("symlink is not an authorized file")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("unavailable file")
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        raise MissingFile("unavailable file") from None
    if not stat.S_ISREG(mode):
        raise ValueError("unavailable file")
    return path


def _validate_assignment(data: Dict[str, Any], overlap: int):
    """Require a single guide and keep Director decisions separate from writing."""
    if data.get("workbench") == "prompt" and "director" not in data:
        return
    director = data.get("director")
    if data.get("workbench") != "director" or not isinstance(director, dict):
        raise ValueError("invalid workbench")
    writers = director.get("writing_skills")
    if (
        not isinstance(writers, list)
        or not writers
        or any(not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"] for row in writers)
    ):
        raise ValueError("invalid writer catalog")
    if director.get("task") in DIRECTOR_TASKS:
        if (
            any("path" in row for row in writers)
            or not isinstance(director.get("schema"), dict)
            or director["schema"].get("type") != "object"
        ):
            raise ValueError("missing Director design schema")
        return
    segments = director.get("segments")
    if (
        director.get("task") != "write"
        or "schema" in director
        or not isinstance(segments, list)
        or len(segments) != 1
        or not isinstance(segments[0], dict)
        or len(writers) != 1
        or writers[0].get("path", "SKILL.md") != "SKILL.md"
    ):
        raise ValueError("expected one assigned segment and writer")
    segment = segments[0]
    if (
        "prompt" in segment
        or not segment.get("id")
        or segment["id"] != director.get("selected")
        or segment.get("skill") != writers[0]["id"]
        or segment.get("overlap_frames") != overlap
        or segment.get("transition") != ("continuation" if overlap else "cut")
    ):
        raise ValueError("assignment does not match the segment design")


def _revision_maps(director: Dict[str, Any]) -> Set[int]:
    """Check the prepared media ID maps before treating their keys as literal IDs."""
    targets = director.get("targets")
    selections = director.get("selections")
    if (
        not isinstance(targets, list)
        or not targets
        or not all(isinstance(key, str) and key for key in targets)
        or not isinstance(selections, dict)
        or len(targets) != len(selections)
        or set(targets) != set(selections)
    ):
        raise ValueError("invalid revision targets")
    for mapping in selections.values():
        if not isinstance(mapping, dict) or not all(isinstance(value, str) and value for value in mapping.values()):
            raise ValueError("invalid revision sources")
    return {id(selections), *(id(mapping) for mapping in selections.values())}


def _manifest(path: Path) -> Dict[str, Any]:
    """Reject duplicate keys and analyses outside top-level references, including the image index."""
    analyses = []

    def unique(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        row = dict(pairs)
        if len(row) != len(pairs):
            raise ValueError("duplicate context field")
        if "audio_analysis" in row:
            analyses.append(row)
        return row

    try:
        data = json.loads(read_text(path), object_pairs_hook=unique)
    except RecursionError:
        raise ValueError("context nesting exceeds limit") from None
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != 3
        or not isinstance(data.get("assets"), list)
        or not isinstance(data.get("references", []), list)
    ):
        raise ValueError("unsupported context manifest")
    documents = data.get("guide_documents")
    if not isinstance(documents, list) or not 1 <= len(documents) <= 128 or "SKILL.md" not in documents:
        raise ValueError("invalid required guide documents")
    for name in documents:
        if Path(*_relative_parts(name)).suffix.lower() not in (".md", ".txt"):
            raise ValueError("invalid guide document")
    director = data.get("director")
    revision = isinstance(director, dict) and director.get("task") in ("revise", "review")
    literal_maps = _revision_maps(director) if revision else set()
    if analyses:
        references = {id(row) for row in data.get("references", [])}
        # Requirements and IDs can coincide with field names.
        coverage = director.get("coverage") if isinstance(director, dict) else None
        for row in analyses:
            if id(row) in literal_maps:
                continue
            if row is coverage and isinstance(row["audio_analysis"], list) and all(isinstance(key, str) for key in row["audio_analysis"]):
                continue
            if id(row) not in references or row.get("kind") != "audio":
                raise ValueError("voice analysis requires an independent audio reference")
    return data


def _traits(value: Any, allowed: Set[str]):
    """Accept only retained, nonempty phrases. Never clean or truncate an approved value."""
    if not isinstance(value, dict) or not value or set(value) - allowed:
        raise ValueError("invalid voice traits")
    for phrase in value.values():
        if (
            not isinstance(phrase, str)
            or not 1 <= len(phrase) <= 120
            or phrase != phrase.strip()
            or not phrase.isprintable()
            or UNSAFE_TRAIT.search(phrase)
        ):
            raise ValueError("invalid voice description")


def _voice(entry: Dict[str, Any]):
    """Validate the compact delivery format independently of the upstream service."""
    value = entry["audio_analysis"]
    if (
        set(entry) - {"kind", "id", "note", "inspect", "name", "audio_analysis"}
        or not isinstance(entry.get("note"), str)
        or len(entry["note"]) > 4096
        or not isinstance(value, dict)
        or set(value) - {"voice_profile", "speaking_style", "observed_delivery"} != {"version", "mode", "source_kind", "source_id"}
        or ("voice_profile" not in value and "speaking_style" not in value)
        or type(value["version"]) is not int
        or value["version"] != 1
        or value["mode"] != "voice_profile"
        or value["source_kind"] != "audio"
        or value["source_id"] != entry["id"]
    ):
        raise ValueError("invalid reviewed audio reference")
    if "voice_profile" in value:
        _traits(value["voice_profile"], {"pitch", "timbre", "texture", "resonance"})
    if "speaking_style" in value:
        _traits(value["speaking_style"], {"vocal_character", "articulation", "language", "dialect", "accent", "prosody"})
    if "observed_delivery" in value:
        _traits(value["observed_delivery"], {"pace", "tone", "emotion", "intensity"})


def _check_voice_scope(director: Dict[str, Any], voices: Set[str]):
    """Require active library entries and the target segments' actual audio bindings."""

    def require_sources(rows: Any, key: str, role: str, required: Set[str]):
        if not isinstance(rows, list) or not rows:
            raise ValueError("missing voice sources")
        found = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get(key), str) or not row[key]:
                raise ValueError("invalid voice source")
            source = row[key]
            if source in required:
                if source in found or row.get(role) != "audio" or row.get("muted", False) is not False:
                    raise ValueError("invalid voice binding")
                found.add(source)
        if found != required:
            raise ValueError("unbound voice reference")

    require_sources(director.get("library"), "id", "kind", voices)
    if director["task"] == "plan":
        return
    selected = director.get("selected")
    segments = director.get("segments")
    if not isinstance(segments, list) or not segments:
        raise ValueError("missing voice assignment")

    def require_bindings(identifier: str, required: Set[str]):
        matches = [row for row in segments if isinstance(row, dict) and row.get("id") == identifier]
        if len(matches) != 1:
            raise ValueError("ambiguous voice assignment")
        require_sources(matches[0].get("bindings"), "asset_id", "role", required)

    if director["task"] in ("revise", "review"):
        # The same recording can have a different clip on each target. Resolve each
        # prepared voice back to the original audio binding within that target.
        found = set()
        for target, mapping in director["selections"].items():
            audio = {key for key, value in mapping.items() if value in voices}
            if audio:
                require_bindings(target, audio)
                found.update(mapping[key] for key in audio)
        if found != voices:
            raise ValueError("unbound voice reference")
        return
    if not isinstance(selected, str) or not selected:
        raise ValueError("missing voice assignment")
    require_bindings(selected, voices)


def context(root: Path = INPUTS) -> Dict[str, Any]:
    """Load bounded metadata and authorize the container paths it advertises."""
    data = _manifest(contained_file(root, "context.json"))
    workbench = data.get("workbench")
    seen = {}
    for index, asset in enumerate(data["assets"], 1):
        if not isinstance(asset, dict) or not isinstance(asset.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]+", asset["id"]):
            raise ValueError("invalid context asset")
        if asset["id"] in seen or asset.get("file") != asset["id"] + ".webp" or asset.get("mime") != "image/webp":
            raise ValueError("duplicate or invalid attachment")
        if type(asset.get("attachment_index")) is not int or asset["attachment_index"] != index or not isinstance(asset.get("note"), str):
            raise ValueError("invalid attachment identity")
        if any(type(asset.get(key)) is not int or not 1 <= asset[key] <= 4000 for key in ("width", "height")):
            raise ValueError("invalid attachment dimensions")
        file = contained_file(root, asset["file"])
        if not 12 <= file.stat().st_size <= 32 * 1024 * 1024:
            raise ValueError("invalid raster image size")
        with file.open("rb") as handle:
            header = handle.read(12)
        if header[:4] != b"RIFF" or header[8:12] != b"WEBP":
            raise ValueError("invalid WebP attachment")
        asset["path"] = "/inputs/" + asset["file"]
        seen[asset["id"]] = asset
    linked = set()

    def link(identifier: str, role: str, resource: Any = None, note: Any = None):
        if identifier not in seen or identifier in linked or seen[identifier].get("role") != role:
            raise ValueError("invalid attachment association")
        asset = seen[identifier]
        if resource is not None and asset.get("resource_id") != resource:
            raise ValueError("attachment resource mismatch")
        if note is not None and asset["note"] != note:
            raise ValueError("attachment note mismatch")
        linked.add(identifier)

    for position, entry in data.get("keyframes", {}).items():
        if position not in ("first", "last"):
            raise ValueError("invalid keyframe role")
        if entry is not None:
            link(entry["asset_id"], position + "_keyframe", entry.get("resource_id"))
    sources = set()
    voices = set()
    for entry in data.get("references", []):
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("id"), str)
            or not 1 <= len(entry["id"]) <= 128
            or entry["id"] in sources
        ):
            raise ValueError("invalid or duplicate source ID")
        sources.add(entry["id"])
        inspection = entry["inspect"]
        if entry["kind"] == "image":
            if len(inspection["asset_ids"]) != 1:
                raise ValueError("image attachment missing")
            for identifier in inspection["asset_ids"]:
                link(identifier, "reference", entry["id"], entry["note"])
        elif entry["kind"] == "video":
            if not 1 <= len(inspection["frames"]) <= 8:
                raise ValueError("invalid video attachment count")
            for frame in inspection["frames"]:
                link(frame["asset_id"], "reference_video_frame", entry["id"], entry["note"])
        elif entry["kind"] != "audio" or inspection != {"type": "none"}:
            raise ValueError("invalid reference type")
        elif "audio_analysis" in entry:
            _voice(entry)
            voices.add(entry["id"])
    motion = data.get("motion")
    if not isinstance(motion, dict) or not isinstance(motion.get("stills"), list) or motion.get("present") is not bool(motion["stills"]):
        raise ValueError("motion presence mismatch")
    head = motion.get("context_length")
    tail = motion.get("tail_trim_frames")
    audio = motion.get("audio_context_length")
    if (
        motion.get("hold") != "masked"
        or type(tail) is not int
        or tail != 17
        or type(head) is not int
        or head not in (0, 5, 22, 39, 56)
        or type(audio) is not int
        or audio != (head + tail if head else 0)
    ):
        raise ValueError("invalid masked motion window")
    _validate_assignment(data, head)
    if workbench == "director" and voices:
        _check_voice_scope(data["director"], voices)
    # A Director writer can continue a planned segment before a previous take exists.
    if (motion["present"] and not head) or (workbench == "prompt" and bool(head) != motion["present"]):
        raise ValueError("motion evidence does not match the continuation")
    if "previous_prompt" in motion:
        previous = motion["previous_prompt"]
        if workbench != "prompt" or motion.get("present") is not True:
            raise ValueError("previous prompt requires a Prompt Workbench continuation")
        if not isinstance(previous, str) or not previous.strip() or len(previous) > MAX_PROMPT_CHARS:
            raise ValueError("invalid previous prompt")
    if workbench == "prompt" and any(key in motion for key in ("notes", "audio_notes", "audio_continuity")):
        raise ValueError("unexpected motion notes")
    for frame in motion.get("stills", []):
        link(frame["asset_id"], "motion", "motion", motion["notes"] if workbench == "director" else "")
    if linked != set(seen):
        raise ValueError("unassociated attachment")
    return data


def skill_text(relative: str, root: Path, inputs: Path) -> str:
    """Authorize a document against this assignment before opening its contents."""
    if not isinstance(relative, str) or Path(relative).suffix.lower() not in (".md", ".txt"):
        raise ValueError("unavailable skill document")
    path = contained_file(root, relative)
    # Keep recoverable path misses distinct from attempts to read another task's documents.
    manifest = _manifest(contained_file(inputs, "context.json"))
    if relative not in manifest["guide_documents"] or path.stat().st_size > MAX_TEXT:
        raise ValueError("unavailable skill document")
    return read_text(path)


def _fenced_body(value: str, labels: Tuple[str, ...]) -> Optional[str]:
    """Read exactly one complete block and exclude only its delimiter lines."""
    # A backtick in a backtick fence's info string makes it an inline mention.
    fences = (m for m in FENCE_LINE.finditer(value) if m[1][0] != "`" or "`" not in m[2])
    opening = next(fences, None)
    closing = next(fences, None)
    if opening is None or closing is None or next(fences, None) is not None:
        return None
    if opening[2].strip(" \t") not in labels or closing[2].strip(" \t") or not closing[1].startswith(opening[1]):
        return None
    body = value[opening.end() : closing.start()].removesuffix("\n").removesuffix("\r")
    return body if body.strip() and "```" not in body else None


def final_response(value: str, design: bool = False) -> str:
    """Extract the single draft from provider output, preserving its body verbatim."""
    if not isinstance(value, str):
        value = ""
    if REFUSAL in value:
        raise WorkbenchResponseError("refused")
    labels = ("json", "markdown", "text", "") if design else ("markdown", "text", "")
    content = _fenced_body(value.removeprefix("\ufeff").strip(), labels)
    if content is None:
        if design:
            raise DirectorResponseError("format")
        raise WorkbenchResponseError("format")
    if design:
        size = len(content.encode("utf-8"))
        if size > 256 * 1024:
            raise DirectorBudgetError(f"Director response is {size} UTF-8 bytes; the output limit is 262144 bytes.")
    elif len(content) > MAX_PROMPT_CHARS:
        raise WorkbenchResponseError("length")
    return content
