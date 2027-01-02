"""Select one role's staged documents and media for a single Workbench task."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from ..common.core import relative_path
from . import director_generation
from .agent_backends import GenerationRequest
from .agent_budget import InputBudgetExceeded, retained, token_estimate
from .agent_guides import DOCUMENT_LIMIT, read_manifest
from .agent_instructions import STAGES, direct_system
from .core import AGENT_IDS, order_picture_items
from .workbench_images import IMAGE_LIMIT, PROCESSING

_WRITER_FORMAT = """For a permitted request, return the entire prompt in exactly one nonempty code block.
The first line must contain exactly three backticks immediately followed by the literal word text.
The last line must contain exactly three backticks. Do not nest blocks or add anything outside the block.
Follow the selected writer's format inside the block. Keep both delimiter lines even if the guide omits them.
Example of the wrapping only. Replace the sample sentence with the full prompt for this clip.
```text
The camera slowly follows a paper boat as it drifts under a bridge.
```"""
_TOOL = re.compile(r"\b(?:get_context|read_skill|MCP|shell|browse the web)\b", re.IGNORECASE)
_BUNDLED_REFERENCES = {
    "prompt": ("practical-tips", "prompt"),
    "plan": ("design", "plan"),
    "refine": ("design", "refine", "suggestions"),
    "revise": ("revise", "suggestions"),
    "review": ("review", "suggestions"),
    "write": ("practical-tips", "director"),
}
_DOCUMENT_PATH = r"[\w./-]+\.(?:md|txt)"
_REFERENCE = re.compile(
    r"""\[[^\[\]\r\n]*\]\((?P<link>[^()\r\n]*)\)"""
    rf"""|(?:^|[\s`("'\[])(?P<mention>{_DOCUMENT_PATH})(?=$|[\s`)"'.,\]])""",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Delivery:
    """One request and the material disclosed in its approval."""

    request: GenerationRequest
    documents: Dict[str, str]
    images: List[Dict[str, Any]]
    prepared: int
    tokens: int
    notes: bool
    previous: bool
    warnings: List[str]
    system_digest: str
    mount: Optional[Path] = None
    voice_scope: bytes = b""
    audio: List[Dict[str, Any]] = field(default_factory=list)

    def scope(self) -> Tuple[Any, ...]:
        """Bind the exact instructions, guides and ordered media to a stage."""
        return (
            self.request.stage,
            self.system_digest,
            tuple(self.documents.items()),
            tuple(row["id"] for row in self.images),
            self.voice_scope,
        )


def _custom_references(root: Path, parent: Path, text: str) -> Iterator[str]:
    """Resolve links and shorthand within one guide's staged documents."""
    for match in _REFERENCE.finditer(text):
        relative = match["mention"]
        if match["link"] is not None:
            # Consume the label even for external links. Only a local document target selects a file.
            target = re.match(rf"({_DOCUMENT_PATH})(?=[#\s]|$)", match["link"], re.IGNORECASE)
            if not target:
                continue
            relative = target[1]
        try:
            candidate = Path(relative_path(relative))
        except ValueError:
            raise ValueError("Custom document references must stay inside the selected guide.") from None

        # Director assigns these mount paths per task. Examples in prose do not select another writer.
        parts = candidate.parts
        if match["mention"] and len(parts) >= 3 and parts[0] == "writing" and parts[1].isdecimal():
            continue

        folders = [parent, root]
        if match["mention"] and "/" not in relative:
            folders.append(root / "references")
        for folder in dict.fromkeys(folders):
            path = folder / candidate
            if path.is_symlink():
                raise ValueError("A guide document cannot be a symbolic link.")
            if path.exists():
                yield path.relative_to(root).as_posix()
                break
        else:
            raise ValueError(f"Missing guide document '{relative}' in the selected guide.")


def _documents(root: Path, key: str, stage: str, context: Dict[str, Any]) -> Dict[str, str]:
    """Use the bundled rules, a custom manifest or recursive local references."""
    bundled = key.startswith("bundled:")
    manifest = None if bundled else read_manifest(root)
    pending = manifest.select(stage, context) if manifest is not None else ["SKILL.md"]
    if bundled:
        if stage in ("prompt", "write"):
            # Ref2VA uses the base guide's shot, camera, dialogue and sound conventions.
            pending.append("references/base-en.txt")
            if key == "bundled:with-ref":
                pending.append("references/ref-en.txt")
        pending.extend(f"references/{name}.md" for name in _BUNDLED_REFERENCES[stage])
        # An empty original still has a revision scope. A planned overlap can lack footage.
        if stage == "write" and "original_prompt" in context["director"]:
            pending.append("references/revision.md")
        if stage in ("prompt", "write") and context["motion"]["context_length"]:
            pending.append("references/motion-context.md")
    pending.reverse()
    resolved_root = root.resolve()
    checked_folders = {root}
    result = {}
    while pending:
        name = pending.pop()
        if name in result:
            continue
        if len(result) >= 128:
            raise ValueError("The task exceeds the limit of 128 guide documents including SKILL.md.")
        relative = Path(name)
        path = root / relative
        try:
            if ".." in relative.parts or relative.is_absolute():
                raise ValueError
            # The staged tree is immutable. Resolve each folder once and reject links at every level.
            if path.parent not in checked_folders:
                if path.parent.resolve() != resolved_root / relative.parent:
                    raise ValueError
                checked_folders.add(path.parent)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > DOCUMENT_LIMIT:
                raise ValueError
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ValueError(f"Missing required guide document '{name[:256]}'.") from None
        except (OSError, RuntimeError, ValueError):
            raise ValueError("A required guide document is missing, unsafe or too large.") from None
        if not text.strip() or "\x00" in text:
            raise ValueError("A required guide document is empty or invalid.")
        result[name] = text
        if not bundled and manifest is None:
            pending.extend(_custom_references(root, path.parent, text))
    return result


def _project(context: Dict[str, Any], assets: List[Dict[str, Any]], mime: str) -> Dict[str, Any]:
    """Rebuild every attachment link, omitting host paths, filenames and unsent stills."""
    kept = {a["id"] for a in assets}

    def visible(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [row for row in rows if row["asset_id"] in kept]

    data = dict(context)
    data["assets"] = [
        {
            **{k: a[k] for k in ("id", "role", "resource_id", "timestamp", "note", "width", "height") if k in a},
            "mime": mime,
            "attachment_index": i,
        }
        for i, a in enumerate(assets, 1)
    ]
    data["keyframes"] = {
        k: {field: row[field] for field in ("asset_id", "resource_id")} if row else None for k, row in context["keyframes"].items()
    }
    data["motion"] = {**context["motion"], "stills": visible(context["motion"]["stills"])}
    data["references"] = []
    for item in context["references"]:
        ref = {k: v for k, v in item.items() if k != "name"}
        if "frames" in item["inspect"]:
            ref["inspect"] = {**item["inspect"], "frames": visible(item["inspect"]["frames"])}
        data["references"].append(ref)
    return data


def hybrid_tags(context: Dict[str, Any]) -> Dict[str, str]:
    """Map Hybrid slots to source IDs independently of the attachment order."""
    references = context["references"]
    assets = context["assets"]
    frames = [a["resource_id"] for a in assets if a["role"] in ("first_keyframe", "last_keyframe")]
    pictures = [row["id"] for row in references if row["kind"] == "image"]
    if "frame_picture_tags" in context or not frames:
        pictures = order_picture_items(context.get("frame_picture_tags", "none"), frames, pictures)
    else:
        pictures = []  # Unknown Hybrid order, leave ambiguous keyframe slots unnumbered.
    videos = [row["id"] for row in references if row["kind"] == "video"]
    audio = [row["id"] for row in references if row.get("include_audio") or row["kind"] == "audio"]
    return {
        f"<{role} {index}>": identifier
        for role, items in (("Picture", pictures), ("Video", videos), ("Audio", audio))
        for index, identifier in enumerate(items, 1)
    }


def _validate_task(stage: str, context: Dict[str, Any], mode: str, schema: Optional[Dict[str, Any]]):
    """Reject conflicting roles or schemas before selecting files or projecting inputs."""
    director = context.get("director")
    if stage not in STAGES:
        raise ValueError("Unknown Workbench task.")
    if stage == "prompt":
        if context.get("workbench") != "prompt" or "director" in context:
            raise ValueError("Expected a standalone prompt assignment.")
    elif context.get("workbench") != "director" or not isinstance(director, dict) or director.get("task") != stage or "schema" in director:
        raise ValueError("The Director assignment does not match the current task.")
    expected = None if stage in ("prompt", "write") else director_generation.response_schema(stage, mode, director)
    if schema != expected:
        raise ValueError("The response schema does not match the current task.")


def compile_request(job: Any, stage: str, context: Dict[str, Any], schema: Optional[Dict[str, Any]]) -> Delivery:
    """Compile one isolated assignment for an MCP mount or a tool-free message."""
    profile = job.selection
    cli = job.options["agent"] in AGENT_IDS
    mode = director_generation.output_mode(job)
    _validate_task(stage, context, mode, schema)
    preview, scope = [], b""
    if getattr(job, "audio", None):
        context, preview, scope = job.audio.project(job, stage, context)
        if len(json.dumps(context, ensure_ascii=False).encode()) > 1024 * 1024:
            raise InputBudgetExceeded("Voice descriptions exceed the 1 MiB context budget. Reduce the selected traits.")
    limits = profile.get("capabilities", {})
    assets = context["assets"] if cli else retained(context["assets"], limits["max_images"])
    mime = "image/webp" if cli or not assets or "image/webp" in limits["image_types"] else "image/png"
    paths = []
    images = []
    for row in assets:
        path = job.directory / (row["id"] + ".webp")
        if (
            path.parent != job.directory
            or path.is_symlink()
            or path.stat().st_size > IMAGE_LIMIT
            or row["mime"] != "image/webp"
            or max(row["width"], row["height"]) > PROCESSING["edge"]
        ):
            raise ValueError("Prepared image is unavailable or too large.")
        paths.append(path)
        images.append({k: row[k] for k in ("id", "role", "resource_id", "timestamp") if k in row})
    key = job.options["skill"]
    root = job.directory / "skill"
    if stage == "write":
        key = context["director"]["segments"][0]["skill"]
        root = job.director.writer_folders[key]
    selected = _documents(root, key, stage, context)
    documents = {}
    guides = []
    warnings = []
    for name, body in selected.items():
        title = key + " / " + name
        documents[title] = hashlib.sha256(body.encode()).hexdigest()
        if not cli:
            guides.append({"document": title, "text": body})
            if key.startswith("custom:") and _TOOL.search(body):
                warnings.append(title + " mentions tools that are unavailable for direct generation.")
    notes = any(a.get("note") for a in assets + context["references"])
    previous = bool(context["motion"].get("previous_prompt"))
    if cli:
        manifest = {**context, "guide_documents": list(selected)}
        if schema is not None:
            manifest["director"] = {**context["director"], "schema": schema}
        text = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))
        manifest_bytes = len(text.encode())
        if manifest_bytes > 1024 * 1024:
            raise InputBudgetExceeded("The prepared context exceeds the 1 MiB budget. Shorten the film or notes.")
        instructions = profile["instructions"][stage]
        if profile.get("context_window"):
            # The MCP manifest already contains the schema. The system prompt stays in the image.
            size = instructions["bytes"] + manifest_bytes + sum(len(body.encode()) for body in selected.values())
            token_estimate(size, len(paths), profile["context_window"], 0)
        return Delivery(
            GenerationRequest(stage, "", text, tuple(paths), schema),
            documents,
            images,
            len(assets),
            0,
            notes,
            previous,
            [],
            instructions["sha256"],
            mount=root,
            voice_scope=scope,
            audio=preview,
        )
    creative = _project(context, assets, mime)
    output = _WRITER_FORMAT
    schema_bytes = 0
    if schema is not None:
        encoded = json.dumps(schema, separators=(",", ":"))
        if mode == "json_schema":
            # The API also sends the schema in response_format.
            schema_bytes = len(encoded.encode())
        output = (
            "Return exactly one nonempty ```json code block containing a JSON object."
            if mode == "fenced_json"
            else "Return exactly one JSON object without fences."
        )
        output += " Follow this JSON Schema.\n" + encoded
    system = direct_system(stage, output)
    text = json.dumps({"context": creative, "guides": guides}, ensure_ascii=False, separators=(",", ":"))
    text = text.replace("<|", "\\u003c|").replace("[INST]", "\\u005bINST]").replace("[/INST]", "\\u005b/INST]")
    system_bytes = system.encode()
    size = len(text.encode()) + len(system_bytes) + schema_bytes
    tokens = token_estimate(size, len(paths), limits["context_tokens"], profile["generation"]["output_tokens"])
    if size + sum(p.stat().st_size for p in paths) > limits["max_request_bytes"] and mime == "image/webp":
        raise InputBudgetExceeded("The request exceeds the profile byte limit.")
    return Delivery(
        GenerationRequest(stage, system, text, tuple(paths), schema),
        documents,
        images,
        len(context["assets"]),
        tokens,
        notes,
        previous,
        warnings,
        hashlib.sha256(system_bytes).hexdigest(),
        voice_scope=scope,
        audio=preview,
    )
