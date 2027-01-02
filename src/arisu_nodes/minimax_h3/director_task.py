"""Prepare a bounded Director task and enforce its writing-skill choices."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from ..common.media import MediaRef, revision_for, source_file
from . import director
from .agent_guides import DOCUMENT_LIMIT, MANIFEST, open_document, read_manifest
from .core import (
    CLIP_FRAME_STEP,
    FPS,
    MIN_CLIP_FRAMES,
    MOTION_WINDOWS,
    RESOURCE_LIMITS,
    MotionFootageError,
    Resource,
    ResourceBundle,
    h3_json,
    min_masked_frames,
    validate_bundle,
)
from .director_media import director_video_ref, library_resources, segment_resources, validate_draft_media, verify_director_video

MAX_SKILL_BYTES = 32 * 1024 * 1024


def writing_catalog(skills: Dict[str, Path]) -> Dict[str, Dict[str, Any]]:
    """Describe discovered writing skills. Incomplete metadata allows manual selection only."""
    rows = {}
    for key, path in skills.items():
        row = {"id": key, "name": path.name, "purpose": "", "inputs": [], "characteristics": "", "automatic": False}
        try:
            with open(path / "director.json", "rb", opener=open_document) as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
                    raise ValueError("invalid writing metadata")
                raw = f.read(8193)
                if len(raw) > 8192:
                    raise ValueError("invalid writing metadata")
                data = h3_json(raw)
            inputs = data["inputs"]
            if (
                isinstance(inputs, list)
                and len(inputs) <= len(director.ROLES)
                and all(role in director.ROLES for role in inputs)
                and all(isinstance(data[k], str) and 0 < len(data[k].strip()) <= 512 for k in ("purpose", "characteristics"))
            ):
                row.update(purpose=data["purpose"], characteristics=data["characteristics"], inputs=inputs, automatic=True)
        except (OSError, KeyError, TypeError, ValueError):
            pass
        rows[key] = row
    return rows


def copy_documents(source: Path, target: Path, remaining: int) -> int:
    """Freeze the selection rules and candidate documents before any model calls."""
    if source.is_symlink():
        raise ValueError("The selected guide changed during preparation.")
    target.mkdir()
    manifest = read_manifest(source)
    declared = None
    if manifest is not None:
        if len(manifest.raw) > remaining:
            raise ValueError("Guide documents exceed the single-task budget.")
        (target / MANIFEST).write_bytes(manifest.raw)
        remaining -= len(manifest.raw)
        declared = manifest.declared()
    for item in source.rglob("*"):
        if item.suffix.lower() not in (".md", ".txt") or item.is_dir():
            continue
        relative = item.relative_to(source)
        if declared is not None and relative.as_posix() not in declared:
            continue
        if item.is_symlink() or not item.resolve().is_relative_to(source.resolve()):
            raise ValueError("The selected guide changed during preparation.")
        with open(item, "rb", opener=open_document) as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError("Invalid guide document.")
            data = f.read(min(DOCUMENT_LIMIT, remaining) + 1)
        if len(data) > min(DOCUMENT_LIMIT, remaining):
            raise ValueError("Guide documents exceed the single-task budget.")
        data.decode("utf-8")
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        remaining -= len(data)
    if not (target / "SKILL.md").is_file():
        raise ValueError("The selected guide changed during preparation.")
    return remaining


@dataclass
class DirectorTask:
    """One creative task frozen at submission, including the full reviewed plan."""

    document: Dict[str, Any]
    task: str
    request: str
    reselect: bool
    catalog: Dict[str, Dict[str, Any]]
    predecessor: Optional[MediaRef] = None
    prior_rules: str = ""
    targets: List[str] = field(default_factory=list)
    mode: str = "direction"
    check: bool = True
    suggestions: List[Dict[str, Any]] = field(default_factory=list)
    predecessors: Dict[str, MediaRef] = field(default_factory=dict)
    selections: Dict[str, Dict[str, str]] = field(default_factory=dict, init=False)
    originals: Dict[str, str] = field(default_factory=dict, init=False)
    bindings: Dict[str, ResourceBundle] = field(default_factory=dict, init=False)
    inventory: List[Dict[str, Any]] = field(default_factory=list, init=False)
    writer_folders: Dict[str, Path] = field(default_factory=dict, init=False, repr=False)
    prepared_document: Optional[Dict[str, Any]] = field(default=None, init=False, repr=False)

    @classmethod
    def capture(cls, value: Any, prompt: Any, node_id: str, skills: Dict[str, Path]) -> DirectorTask:
        """Capture the film and the optional previous take for a continuation revision."""
        task = value.get("task") if isinstance(value, dict) else None
        fields = {"task", "request"}
        if task == "revise":
            fields.update(("targets", "mode", "check", "suggestions", "predecessors", "prior_rules"))
        else:
            fields.update(("reselect_skill", "predecessor"))
        if task not in ("plan", "refine", "revise") or set(value) - fields:
            raise ValueError("Choose a film plan, a segment revision or a batch revision.")
        request, reselect = value.get("request", ""), value.get("reselect_skill", False)
        if not isinstance(request, str) or "\x00" in request or len(request) > 16384 or type(reselect) is not bool:
            raise ValueError("Invalid Director revision request.")
        node = prompt.get(node_id) if isinstance(prompt, dict) else None
        if (
            not isinstance(node, dict)
            or node.get("class_type") != "ArisuMiniMaxH3DirectorWorkbench"
            or not isinstance(node.get("inputs"), dict)
        ):
            raise ValueError("Select a Director Workbench.")
        inputs = node["inputs"]
        document = director.parse_document(inputs.get("film_json"))
        if task == "plan" and not document["film"]["brief"].strip():
            raise ValueError("Enter the film requirements before planning.")
        if task == "plan" and request.strip():
            raise ValueError("Edit the film requirements before replanning.")
        if task == "refine" and (not document["selected"] or not request.strip()):
            raise ValueError("Select a segment and enter a revision request.")
        catalog = writing_catalog(skills)
        selected = cls(document, task, request, reselect, catalog)
        if task == "revise":
            selected.capture_revision(value)
        forced = selected.fixed_choices()
        missing = [f"{segment}: {skill}" for segment, skill in forced.items() if skill and skill not in catalog]
        if missing:
            raise ValueError("Choose a replacement for the unavailable writing skill (" + ", ".join(missing) + ").")
        receipt = value.get("predecessor")
        if receipt is not None:
            if not isinstance(receipt, dict) or set(receipt) - {"revision"} != {"segment", "take", "project", "video"}:
                raise ValueError("Invalid Director predecessor receipt.")
            segments = document["segments"]
            index = next((i for i, segment in enumerate(segments) if segment["id"] == document["selected"]), -1)
            if (
                task != "refine"
                or index <= 0
                or segments[index]["transition"] != "continuation"
                or receipt["segment"] != segments[index - 1]["id"]
            ):
                raise ValueError("The predecessor must belong to the segment immediately before the selected continuation.")
            selected.predecessor = director_video_ref(receipt["take"], receipt["video"], receipt["project"])
        return selected

    def capture_revision(self, value: Dict[str, Any]):
        """Resolve explicit targets in film order. A changed continuation chain has no usable old tail."""
        segments = self.document["segments"]
        requested = value.get("targets")
        if not isinstance(requested, list) or not 1 <= len(requested) <= len(segments) or not all(isinstance(v, str) for v in requested):
            raise ValueError("Select at least one segment to revise.")
        self.targets = [s["id"] for s in segments if s["id"] in requested]
        if len(self.targets) != len(requested):
            raise ValueError("Select each existing segment at most once.")
        self.mode, self.check = value.get("mode"), value.get("check")
        if not self.request.strip() or self.mode not in ("prompts", "direction") or type(self.check) is not bool:
            raise ValueError("Enter the revision and choose its scope and review settings.")
        self.prior_rules = value.get("prior_rules", "")
        if not isinstance(self.prior_rules, str) or len(self.prior_rules) > 32768 or "\x00" in self.prior_rules:
            raise ValueError("Invalid prior revision rules.")
        self.suggestions = value.get("suggestions", [])
        director.validate_suggestions(self.suggestions, set(self.targets))
        receipts = value.get("predecessors", {})
        if not isinstance(receipts, dict) or set(receipts) - set(self.targets):
            raise ValueError("Unexpected Director predecessor.")
        changed = False
        for index, segment in enumerate(segments):
            key = segment["id"]
            if segment["transition"] == "cut":
                changed = False
            if key not in self.targets:
                continue
            director.segment_setup(self.document, key)
            if not segment["skill"]:
                raise ValueError(f"Segment {key}: choose a writing skill before revising.")
            if key in receipts:
                receipt = receipts[key]
                if (
                    not isinstance(receipt, dict)
                    or set(receipt) != {"segment", "take", "project", "video"}
                    or not index
                    or changed
                    or segment["transition"] != "continuation"
                    or receipt["segment"] != segments[index - 1]["id"]
                ):
                    raise ValueError("A continuation needs the unchanged immediate predecessor.")
                self.predecessors[key] = director_video_ref(receipt["take"], receipt["video"], receipt["project"])
            changed = True

    def revision_resources(self, roots: Mapping[str, str]) -> ResourceBundle:
        """Stage each distinct effective selection once, even for different crops of one library card."""
        assets = {a["id"]: dict(a) for a in self.document["assets"]}
        variants: Dict[Resource, str] = {}
        items = []
        counter = 0
        for key in self.targets:
            bundle = segment_resources(self.document, roots, key)
            validate_bundle(bundle)
            self.bindings[key] = bundle
            self.selections[key] = {}
            for item in bundle.sources():
                original = item.id
                asset = assets[original]
                if asset.get("revision", item.revision) != item.revision:
                    raise ValueError("An asset changed while preparing the film.")
                asset["revision"] = item.revision
                if item not in variants:
                    alias = original
                    while alias in self.originals or (alias != original and alias in assets):
                        counter += 1
                        alias = f"selection_{counter}"
                    variants[item] = alias
                    self.originals[alias] = original
                    items.append(replace(item, id=alias))
                    row = {"id": alias, "kind": item.kind, "note": asset.get("note", "")}
                    if item.crop:
                        row["crop"] = dict(zip(("left", "top", "width", "height"), item.crop))
                    if item.clip:
                        row["clip"] = dict(zip(("start", "end"), item.clip))
                    if item.kind == "video":
                        row["include_audio"] = item.include_audio
                    self.inventory.append(row)
                self.selections[key][original] = variants[item]
        self.prepared_document = {**self.document, "assets": list(assets.values())}
        return ResourceBundle(None, None, *(tuple(item for item in items if item.kind == kind) for kind in ("image", "video", "audio")))

    def prepare_resources(self, roots: Mapping[str, str]) -> ResourceBundle:
        """Freeze the revisions inspected by the agent and each reference's effective soundtrack."""
        if self.task == "revise":
            for key, item in list(self.predecessors.items()):
                try:
                    self.predecessors[key] = self._verified_take(roots, item)
                except MotionFootageError:
                    del self.predecessors[key]
            self.validate_writers([s for s in self.document["segments"] if s["id"] in self.targets])
            return self.revision_resources(roots)
        if self.predecessor:
            try:
                self.check_predecessor(roots)
            except MotionFootageError:
                # A missing take at capture permits the existing plan-only revision.
                self.predecessor = None
        doc = self.document
        plan = self.task == "plan"
        resources = library_resources(doc, roots) if plan else segment_resources(doc, roots, doc["selected"])
        assets = {asset["id"]: asset for asset in doc["assets"]}
        for item in resources.sources():
            asset = {**assets[item.id], "revision": item.revision}
            if item.kind == "video":
                asset["include_audio"] = item.include_audio
            assets[item.id] = asset
        self.prepared_document = {**doc, "assets": list(assets.values())}
        return resources

    def check_predecessor(self, roots: Mapping[str, str]):
        """Pin the take at preparation and reject replacement after its frames enter review."""
        if self.predecessor:
            self.predecessor = self._verified_take(roots, self.predecessor)
        for item in self.predecessors.values():
            self._verified_take(roots, item)

    @staticmethod
    def _verified_take(roots: Mapping[str, str], item: MediaRef) -> MediaRef:
        verify_director_video(roots, item)
        try:
            with source_file(roots, item) as handle:
                if not item.revision:
                    return MediaRef(item.root, item.path, revision_for(os.fstat(handle.fileno())))
                return item
        except (OSError, ValueError):
            raise MotionFootageError("The predecessor changed. Prepare the revision again.") from None

    def fixed_choices(self) -> Dict[str, str]:
        """Return writing skill restrictions for existing segments and newly planned segments."""
        film_skill = self.document["film"]["writing_skill"]
        if self.task == "revise":
            return {s["id"]: s["skill"] for s in self.document["segments"] if s["id"] in self.targets}
        chosen = {"New segments": film_skill} if self.task == "plan" else {}
        for segment in self.document["segments"]:
            if self.task == "refine" and segment["id"] != self.document["selected"]:
                continue
            if segment["skill_locked"]:
                chosen[segment["id"]] = segment["skill"]
            elif film_skill or self.task == "plan" or self.reselect:
                chosen[segment["id"]] = film_skill
            else:
                chosen[segment["id"]] = segment["skill"]
        return chosen

    def stage(self, target: Path, skills: Dict[str, Path], remaining: int, directors: Dict[str, Path]) -> Dict[str, Any]:
        """Snapshot the director and eligible writers in independent, host-selected roots."""
        source = directors.get(self.document["film"]["director_skill"])
        if source is None:
            raise ValueError("The selected Director skill is unavailable. Choose a replacement in Film Setup.")
        remaining = copy_documents(source, target, min(remaining, MAX_SKILL_BYTES))
        fixed = set(self.fixed_choices().values())
        options = []
        writers = target.parent / "writing"
        writers.mkdir()
        for key, row in self.catalog.items():
            if key not in fixed and (not row["automatic"] or "" not in fixed):
                continue
            if key not in skills:
                raise ValueError(f"Writing skill {key} became unavailable. Generate again.")
            folder = writers / str(len(options) + 1)
            remaining = copy_documents(skills[key], folder, remaining)
            self.writer_folders[key] = folder
            options.append(row)
        doc = self.prepared_document or self.document
        # Asset locations, revisions and render receipts are host data. Expose creative metadata only.
        return {
            "task": self.task,
            "request": self.request,
            "reselect_skill": self.reselect,
            "writing_skills": options,
            "film": doc["film"],
            **(
                {
                    "targets": self.targets,
                    "prior_rules": self.prior_rules,
                    "mode": self.mode,
                    "check": self.check,
                    "suggestions": self.suggestions,
                    "selections": self.selections,
                }
                if self.task == "revise"
                else {}
            ),
            "library": self.inventory
            if self.task == "revise"
            else [
                {k: a[k] for k in ("id", "kind", "note", "muted", "crop", "crop_basis_ratio", "clip", "include_audio") if k in a}
                for a in doc["assets"]
                if not a.get("muted")
            ],
            "outline": doc["outline"],
            "continuity": doc["continuity"],
            "coverage": doc["coverage"],
            "segments": [
                {
                    k: s[k]
                    for k in (
                        "id",
                        "intent",
                        "seconds",
                        "transition",
                        "overlap_frames",
                        "prompt",
                        "opening",
                        "closing",
                        "bindings",
                        "skill",
                        "skill_reason",
                        "skill_locked",
                    )
                }
                for s in doc["segments"]
            ],
            "selected": doc["selected"],
            "limits": {
                "fps": FPS,
                "frame_grid_start": MIN_CLIP_FRAMES,
                "frame_grid_step": CLIP_FRAME_STEP,
                "tail_trim_frames": CLIP_FRAME_STEP,
                "overlap_windows": [int(value) for value in MOTION_WINDOWS],
                "min_sample_frames_by_overlap": {value: min_masked_frames(int(value)) for value in MOTION_WINDOWS},
                "max_segments": director.MAX_SEGMENTS,
                "max_bindings_per_role": {role: RESOURCE_LIMITS.get(role, 1) for role in director.ROLES},
                "max_result_utf8_bytes": director.RESULT_LIMIT,
            },
        }

    def validated_result(
        self,
        raw: Dict[str, Any],
        roots: Mapping[str, str],
    ) -> Dict[str, Any]:
        """Normalize a full plan or replacement and verify the task's media before review."""
        prepared = self.prepared_document or self.document
        if self.task == "revise":
            # Recheck the assembled host-owned copy, including all timing, tags and locked fields.
            revised = raw["changes"]
            if [s["id"] for s in revised] != self.targets or self.check != (raw["review"] is not None):
                raise ValueError("Incomplete revision.")
            changes = {s["id"]: s for s in revised}
            unlocked = {"prompt", "intent", "opening", "closing"} if self.mode == "direction" else {"prompt"}
            for s in self.document["segments"]:
                if s["id"] in changes:
                    after = changes[s["id"]]
                    if set(s) != set(after) or any(s[k] != after[k] for k in set(s) - unlocked):
                        raise ValueError("A locked field changed.")
            candidate = {**prepared, "segments": [changes.get(s["id"], s) for s in prepared["segments"]]}
            for key in self.targets:
                director.segment_snapshot(candidate, key)
            self.validate_writers(revised)
            result = raw
        else:
            result = director.validate_draft(self.document, self.task, raw, prepared_assets=prepared["assets"])
            self.validate_writers(result["segments"] if self.task == "plan" else [result["segment"]])
        validate_draft_media(prepared, result, self.task, roots)
        return result

    def validate_writers(self, segments: List[Dict[str, Any]]):
        """Enforce locked choices and automatic eligibility before writing and after assembly."""
        fixed = self.fixed_choices()
        for segment in segments:
            key = segment["skill"]
            required = fixed.get(segment["id"], self.document["film"]["writing_skill"])
            row = self.catalog.get(key)
            if not row or (required and key != required) or (not required and not row["automatic"]):
                raise ValueError(
                    f"Segment {segment['id']}: choose an available writing skill that respects the selection ({required or key})."
                )
            roles = {binding["role"] for binding in segment["bindings"]}
            if row["automatic"] and roles.difference(row["inputs"]):
                raise ValueError(f"Segment {segment['id']}: {key} does not support the bound asset roles.")
            if not required and not segment["skill_reason"].strip():
                raise ValueError(f"Segment {segment['id']}: explain the automatic skill selection.")
