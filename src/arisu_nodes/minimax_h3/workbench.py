"""Preparation jobs and bounded, workflow-scoped Workbench media cache."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from ..common.core import relative_path
from ..common.media import MediaRef
from ..worker import worker_command, worker_environment
from .agent_activity import AgentBusy
from .agent_backends import Profiles
from .agent_context import Delivery, hybrid_tags
from .agent_docker import ASSETS, DockerAgents, cli_selection
from .agent_generation import GenerationJob
from .core import (
    AGENT_IDS,
    CLIP_FRAME_STEP,
    FPS,
    MOTION_SAMPLE_LIMIT,
    MOTION_SAMPLE_STRIDE,
    MotionFootageError,
    ResourceBundle,
    VideoSettings,
    audio_options,
    audio_sources,
    validate_bundle,
    validate_masked_overlap,
    workbench_options,
)
from .director import segment_frames
from .director_media import verify_director_video
from .director_task import DirectorTask, copy_documents
from .media import validate_workbench_source
from .voice_review import VoiceCache, VoiceReview
from .workbench_context import context_inputs
from .workbench_images import IMAGE_LIMIT, PROCESSING, encode_image

logger = logging.getLogger(__name__)
CACHE_LIMIT = 2 * 1024 * 1024 * 1024
CACHE_TTL = 1800
PREPARATION_TIMEOUT = 10 * 60
GENERATION_TIMEOUT = 60 * 60


def _role_options(value: Dict[str, Any], skill: str) -> Dict[str, Any]:
    """Accept only agent selection fields. The film owns all creative inputs."""
    selection = {"model"} if value.get("agent", "codex") in AGENT_IDS else {"selection_id", "revision"}
    if value.keys() - {"agent", "effort", *selection}:
        raise ValueError("Unsupported Director option.")
    base = dict(value)
    overrides = {key: base.pop(key) for key in ("effort", "model") if key in base}
    return {**workbench_options({**base, "skill": skill}), **overrides}


def _director_roles(value: Any, skill: str) -> List[Dict[str, Any]]:
    """Share the Director model by default, with independent effort inheritance."""
    if not isinstance(value, dict):
        raise TypeError("Invalid Director options.")
    director = dict(value)
    writer = director.pop("writer", {})
    if not isinstance(writer, dict):
        raise TypeError("Invalid Writer options.")
    roles = [_role_options(director, skill)]
    if "agent" not in writer:
        if writer.keys() - {"effort"}:
            raise ValueError("Select a Writer agent before choosing a different model.")
        if not writer and "effort" not in director:
            return roles
        director.pop("effort", None)
        writer = {**director, **writer}
    roles.append(_role_options(writer, skill))
    return roles


def skill_catalog(directory: Path, *, directors: bool = False) -> Dict[str, Path]:
    """Discover bounded guides for one role. Keep published flat custom writers readable."""
    role = "director" if directors else "writing"
    result = {}
    for prefix, base in (("bundled", ASSETS / "skills"), ("custom", directory / "skills")):
        if base.parent.is_symlink() or base.is_symlink() or not base.is_dir():
            continue
        roots = [base / role]
        if not directors and prefix == "custom":
            roots.append(base)
        for root in roots:
            if root.is_symlink() or not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if len(result) >= 256:
                    break
                key = prefix + ":" + child.name
                if key in result or len(key) > 160 or child.is_symlink() or not child.is_dir() or child.resolve().parent != root.resolve():
                    continue
                definition = child / "SKILL.md"
                if definition.is_symlink() or not definition.is_file():
                    continue
                paths = list(child.rglob("*"))
                if root == base and child.name in ("director", "writing") and any(p.name == "SKILL.md" and p != definition for p in paths):
                    continue  # A role directory cannot also expose the guides below it as one legacy writer.
                if any(p.is_symlink() or (not p.is_file() and not p.is_dir()) for p in paths):
                    continue
                if sum(p.stat().st_size for p in paths if p.is_file()) <= 16 * 1024 * 1024:
                    result[key] = child
    return result


@dataclass
class Generation:
    """A one-shot preparation capability; never a persisted workflow permission."""

    id: str
    node_id: str
    workflow: str
    options: Dict[str, Any]
    selection: Dict[str, Any]
    directory: Path
    graph: Dict[str, Any]
    preparation_deadline: float = field(default_factory=lambda: time.monotonic() + PREPARATION_TIMEOUT)
    cancelled: threading.Event = field(default_factory=threading.Event)
    prepared: threading.Event = field(default_factory=threading.Event)
    preparation_done: threading.Event = field(default_factory=threading.Event)
    director: Optional[DirectorTask] = None
    writer: Optional[Tuple[Dict[str, Any], Dict[str, Any]]] = None
    cpu_context: bool = False
    context_graph: Dict[str, Any] = field(default_factory=dict)
    vae_revision: str = ""
    state: str = "preparing"
    error: str = ""
    draft: str = ""
    taken: bool = False
    resources: Optional[ResourceBundle] = None
    settings: Optional[VideoSettings] = None
    motion: List[Dict[str, Any]] = field(default_factory=list)
    motion_source: Optional[MediaRef] = None
    previous_prompt: Optional[str] = None
    roots: Dict[str, str] = field(default_factory=dict)
    queue_finished: Optional[Callable[[], bool]] = None
    generation_started: Optional[float] = None
    finished_at: Optional[float] = None

    generation: Optional[GenerationJob] = None
    audio: Optional[VoiceReview] = None
    analysis_workbench: str = ""
    phase: str = "prepare"
    owner_token: str = ""
    submission_id: str = ""
    prompt_id: Optional[str] = None
    director_tail_frames: Optional[bool] = None

    def check_preparation_time(self):
        """Stop cancelled or expired work before handing off to the agent."""
        if self.cancelled.is_set():
            raise ValueError("generation cancelled")
        if time.monotonic() >= self.preparation_deadline:
            raise ValueError(f"Workflow preparation timed out after {PREPARATION_TIMEOUT // 60} minutes.")

    def wait_for_preparation(self):
        """Wait for queued inputs within the preparation time limit."""
        while not self.prepared.wait(0.1):
            self.check_preparation_time()
            if self.queue_finished and self.queue_finished():
                raise ValueError("preparation did not complete; check the connected loaders and ComfyUI execution error")
        self.check_preparation_time()
        if self.error:
            raise ValueError(self.error)

    def public(self) -> Dict[str, Any]:
        """Return UI state, excluding physical paths and runtime capabilities."""
        state = self.state
        elapsed = None
        if self.generation_started is not None:
            end = self.finished_at if self.finished_at is not None else time.monotonic()
            elapsed = max(0, int((end - self.generation_started) * 1000))
        result = {"id": self.id, "state": state, "error": self.error, "draft": self.draft, "generation_elapsed_ms": elapsed}
        if self.generation:
            result.update(self.generation.public())
            if result["state"] != "complete":
                result["draft"] = ""
        if self.director_tail_frames is not None:
            result["director_tail_frames"] = self.director_tail_frames
        elif (state == "complete" or self.generation) and self.director and self.director.task == "refine":
            result["director_tail_frames"] = bool(self.motion)
        return result


def _keyframe(assets: List[Dict[str, Any]], role: str) -> Optional[Dict[str, Any]]:
    """Return the MCP keyframe row for a staged first/last lock."""
    item = next((asset for asset in assets if asset.get("role") == role), None)
    if item is None:
        return None
    return {"asset_id": item["id"], "name": item.get("name", ""), "resource_id": item.get("resource_id")}


def _inspect(item: Any, assets: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Describe what the agent may read for one Studio card."""
    if item.kind == "image":
        return {
            "type": "image",
            "asset_ids": [asset["id"] for asset in assets if asset.get("resource_id") == item.id and asset.get("role") == "reference"],
        }
    if item.kind == "video":
        return {
            "type": "stills",
            "frames": [
                {"asset_id": asset["id"], "timestamp": asset.get("timestamp")}
                for asset in assets
                if asset.get("resource_id") == item.id and asset.get("role") == "reference_video_frame"
            ],
        }
    return {"type": "none"}


def job_context(job: Generation, assets: List[Dict[str, Any]], resources: ResourceBundle) -> Dict[str, Any]:
    """Build the version-3 Workbench MCP manifest from staged media."""
    settings = job.settings
    frames = settings.length if settings else None
    present = bool(job.motion)
    overlap = 0
    aspect = settings.aspect_ratio if settings else None
    if job.director:
        doc = job.director.document
        film = doc["film"]
        aspect = film["aspect_ratio"]
        if job.director.task == "refine":
            segment = next(s for s in doc["segments"] if s["id"] == doc["selected"])
            seconds = segment["seconds"]
            overlap = segment["overlap_frames"] if segment["transition"] == "continuation" else 0
            # A local revision may repair a duration made invalid by tighter film limits.
            if film["min_seconds"] <= seconds <= film["max_seconds"]:
                frames = segment_frames(seconds, film["min_seconds"], film["max_seconds"])
    elif present:
        overlap = job.options["context_length"]
    duration = frames / FPS if frames else None
    if frames is not None and not job.director:
        validate_masked_overlap(frames, overlap)
    delivered = (frames - overlap - CLIP_FRAME_STEP) / FPS if frames else None
    director_notes = {a["id"]: a.get("note", "") for a in job.director.document["assets"]} if job.director else {}
    if job.director:
        director_notes.update({alias: director_notes[source] for alias, source in job.director.originals.items()})
    references = []
    for item in resources.images + resources.videos + resources.audios:
        if item.muted:
            continue
        key = job.options["source_id"] + ":" + item.id + ":" + item.root + ":" + item.path
        entry: Dict[str, Any] = {
            "id": item.id,
            "kind": item.kind,
            "name": Path(item.path).name,
            "note": director_notes.get(item.id, job.options["reference_notes"].get(key, "")),
            "inspect": _inspect(item, assets),
        }
        if item.kind == "video":
            entry["include_audio"] = item.include_audio
        references.append(entry)
    attached = []
    notes = {**director_notes, **{entry["id"]: entry["note"] for entry in references}}
    for index, asset in enumerate(assets):
        note = "" if asset["role"] == "motion" else notes.get(asset.get("resource_id"), "")
        attached.append({**asset, "path": "/inputs/" + asset["file"], "attachment_index": index + 1, "note": note})
    motion = {
        "present": present,
        "hold": "masked",
        "context_length": overlap,
        "audio_context_length": overlap + CLIP_FRAME_STEP if overlap else 0,
        "tail_trim_frames": CLIP_FRAME_STEP,
        "sample_duration_seconds": duration,
        "delivered_duration_seconds": delivered,
        "stills": [{"asset_id": asset["id"], "timestamp": asset.get("timestamp")} for asset in job.motion],
    }
    if job.director:
        # Existing Director writing skills receive their original motion fields.
        motion.update(notes="", audio_notes="")
    elif present and job.previous_prompt is not None:
        motion["previous_prompt"] = job.previous_prompt
    context = {
        "version": 3,
        "workbench": "director" if job.director else "prompt",
        "duration_seconds": duration,
        "frame_count": frames,
        "aspect_ratio": aspect,
        "trigger_words": job.options["trigger_words"],
        "requirements": job.options["requirements"],
        "motion": motion,
        "keyframes": {"first": _keyframe(assets, "first_keyframe"), "last": _keyframe(assets, "last_keyframe")},
        "assets": attached,
        "references": references,
    }
    if not job.director and "frame_picture_tags" in job.options:
        context["frame_picture_tags"] = job.options["frame_picture_tags"]
    if not job.director:
        context["hybrid_tags"] = hybrid_tags(context)
    return context


class Workbench:
    """Own one generation until every worker, queue entry and transport exits."""

    generation_timeout = GENERATION_TIMEOUT

    def __init__(self, directory: Path, temp: Path):
        self.directory = directory
        self.temp = temp
        self.agents = DockerAgents(directory)
        self.profiles = Profiles(directory)
        self.voices = VoiceCache()
        self.server: Any = None
        self.jobs: Dict[str, Generation] = {}
        self.cache: Dict[str, Dict[str, Any]] = {}
        self.released: Dict[str, float] = {}
        self.lock = threading.RLock()

    def create(
        self, node_id: str, workflow: str, options: Any, graph: Dict[str, Any], director: Optional[DirectorTask] = None
    ) -> Generation:
        """Reserve the shared agent guard and issue a fresh preparation capability."""
        audio = None
        if isinstance(options, dict) and "audio_analysis" in options:
            options = dict(options)
            choice = audio_options(options.pop("audio_analysis"))
            audio = VoiceReview(choice["saved"])
        roles = _director_roles(options, director.document["film"]["director_skill"]) if director else [workbench_options(options)]
        options = roles[0]
        if options["skill"] not in skill_catalog(self.directory, directors=director is not None):
            if director:
                raise ValueError("Select an available Director skill in Film Setup.")
            raise ValueError("selected skill is unavailable")
        cli_agents = {role["agent"] for role in roles if role["agent"] in AGENT_IDS}
        with self.agents.discovery:
            status = self.agents.status() if cli_agents else {}
            selections = [cli_selection(status, role) if role["agent"] in AGENT_IDS else self.profiles.resolve(role) for role in roles]
            identifier = uuid.uuid4().hex
            job = Generation(
                identifier,
                node_id,
                workflow,
                options,
                selections[0],
                self.temp / identifier,
                graph,
                director=director,
                audio=audio,
                writer=(roles[1], selections[1]) if len(roles) > 1 and roles[1] != options else None,
            )
            images = {agent: status["agents"][agent]["image_id"] for agent in cli_agents}
            if not self.agents.guard.acquire(blocking=False):
                raise AgentBusy("Workbench is busy")
        return self._register(job, images)

    def create_audio(self, node_id: str, workflow: str, workbench: str, options: Any, sources: Any, roots: Dict[str, str]) -> Generation:
        """Reserve an audio-only job without resolving a writing role or issuing a preparation capability."""
        items, notes = audio_sources(sources)
        choice = audio_options(options, analyze=True)
        settings = {"agent": "audio"}
        profile = {}
        if "selection_id" in choice:
            settings.update(selection_id=choice["selection_id"], revision=choice["revision"])
            profile = self.profiles.resolve(settings)
        audio = VoiceReview(choice.get("saved", []), profile=profile, reanalyze=choice.get("reanalyze", False))
        identifier = uuid.uuid4().hex
        job = Generation(
            identifier,
            node_id,
            workflow,
            {**settings, "reference_notes": notes},
            profile,
            self.temp / identifier,
            {},
            analysis_workbench=workbench,
            audio=audio,
            resources=ResourceBundle(audios=items),
            roots=roots,
        )
        if not self.agents.guard.acquire(blocking=False):
            raise AgentBusy("Workbench is busy")
        return self._register(job, {})

    def _register(self, job: Generation, images: Dict[str, str]) -> Generation:
        """Publish one guarded job and release the guard on any admission failure."""
        created = False
        try:
            # A cached Ready response can outlive the image or its local build inputs.
            for agent, identifier in images.items():
                if self.agents.require_current_image(agent) != identifier:
                    raise AgentBusy("The selected CLI image changed. Refresh Settings and prepare again.")
            self.temp.mkdir(parents=True, exist_ok=True)
            if self.temp.is_symlink():
                raise ValueError("invalid cache destination")
            self.reap()
            if job.analysis_workbench:
                try:
                    job.resources = ResourceBundle(
                        audios=tuple(validate_workbench_source(job.roots, item) for item in job.resources.audios)
                    )
                except (OSError, ValueError, KeyError):
                    raise ValueError("Cannot verify the selected audio sources. Reselect them and try again.") from None
            job.directory.mkdir(mode=0o700)
            created = True
            job.generation = GenerationJob(self, job)
            if not job.director and not job.analysis_workbench:
                job.graph[job.node_id]["inputs"]["prepare_job"] = job.id
            with self.lock:
                if job.workflow in self.released:
                    raise ValueError("workflow was closed during preparation")
                self.jobs[job.id] = job
            self.agents.begin_logs(job.options["agent"], "analyze-audio" if job.analysis_workbench else "generate", job.id)
            message = "Checking audio selections…" if job.analysis_workbench else "Preparing workflow and selected references…"
            self.agents.log("[prepare] " + message)
            return job
        except BaseException:
            if created:
                shutil.rmtree(job.directory, ignore_errors=True)
            self.agents.guard.release()
            raise

    def get(self, identifier: str) -> Generation:
        """Resolve an existing job without treating client-provided paths as capabilities."""
        with self.lock:
            job = self.jobs.get(identifier)
        if job is None:
            raise ValueError("Workbench job is unavailable")
        return job

    def preparation(self, identifier: str, node_id: Optional[str] = None) -> Generation:
        """Require a current, matching, unconsumed preparation job."""
        job = self.get(identifier)
        if job.analysis_workbench or job.state != "preparing" or job.prepared.is_set():
            raise ValueError("Workbench preparation expired")
        job.check_preparation_time()
        if node_id is not None and str(node_id) != job.node_id:
            raise ValueError("Workbench preparation target changed")
        return job

    def take(self, identifier: str, node_id: Optional[str] = None) -> Generation:
        """Mark the execution worker before any VAE or file side effects."""
        with self.lock:
            job = self.preparation(identifier, node_id)
            if job.taken:
                raise ValueError("Workbench preparation has already been consumed")
            job.taken = True
            return job

    def used_bytes(self) -> int:
        """Count partial files, excluding symlinks, before reserving new writes."""
        return sum(p.stat().st_size for p in self.temp.rglob("*") if p.is_file() and not p.is_symlink())

    def link_file(self, original: Path, target: Path):
        """Create an exclusive immutable job/cache reference within the byte budget."""
        if original.is_symlink() or not original.is_file() or original.stat().st_size + self.used_bytes() > CACHE_LIMIT:
            raise ValueError("Workbench media cache capacity exceeded or entry unavailable")
        os.link(original, target, follow_symlinks=False)

    def restore_assets(self, job: Generation, key: str) -> Optional[List[Dict[str, Any]]]:
        """Reuse prepared files only after callers validate current source revisions."""
        with self.lock:
            cached = self.cache.get(key)
            if not cached or not cached["path"].is_dir() or cached["path"].is_symlink():
                return None
            for asset in cached["assets"]:
                self.link_file(cached["path"] / asset["file"], job.directory / asset["file"])
            cached["used"] = time.monotonic()
            cached["workflows"].add(job.workflow)
            return [dict(asset) for asset in cached["assets"]]

    def store_assets(self, job: Generation, key: str, assets: List[Dict[str, Any]]):
        """Cache immutable staged media; no tensors or source paths are retained."""
        with self.lock:
            if key in self.cache:
                return
            destination = self.temp / ("cache-" + key + "-" + uuid.uuid4().hex)
            destination.mkdir()
            try:
                for asset in assets:
                    self.link_file(job.directory / asset["file"], destination / asset["file"])
            except BaseException:
                shutil.rmtree(destination, ignore_errors=True)
                raise
            self.cache[key] = {"path": destination, "used": time.monotonic(), "workflows": {job.workflow}, "assets": assets}

    def cache_motion(self, job: Generation, key: str, frames: Optional[List[Image.Image]] = None) -> bool:
        """Cache ordered stills with timestamps in seconds from the first observation."""
        if frames is None:
            assets = self.restore_assets(job, key)
            if assets is None:
                return False
            job.motion = assets
            return True
        if not 1 <= len(frames) <= MOTION_SAMPLE_LIMIT:
            raise ValueError("invalid motion frame count")
        for index, frame in enumerate(frames):
            target = job.directory / (uuid.uuid4().hex + ".webp")
            encoded = io.BytesIO()
            dimensions = encode_image(frame, encoded, CACHE_LIMIT - self.used_bytes())
            with target.open("xb") as output:
                output.write(encoded.getvalue())
            job.motion.append(
                {
                    "id": target.stem,
                    "file": target.name,
                    "mime": "image/webp",
                    "role": "motion",
                    "resource_id": "motion",
                    "timestamp": index * MOTION_SAMPLE_STRIDE / FPS,
                    "sequence_index": index,
                    **dimensions,
                }
            )
        self.store_assets(job, key, job.motion)
        return True

    def enforce_budget(self):
        """Count partial files as well as complete cached entries."""
        if self.used_bytes() > CACHE_LIMIT:
            raise ValueError("Workbench media cache capacity exceeded")

    def reap(self, workflow: Optional[str] = None):
        """Expire idle caches and finished jobs, or release a closed workflow."""
        self.voices.clear(workflow)
        if self.temp.is_symlink():
            return
        now = time.monotonic()
        with self.lock:
            self.released = {key: at for key, at in self.released.items() if now - at < CACHE_TTL}
            for key, value in list(self.cache.items()):
                if workflow:
                    value["workflows"].discard(workflow)
                if now - value["used"] > CACHE_TTL or not value["workflows"]:
                    shutil.rmtree(value["path"], ignore_errors=True)
                    del self.cache[key]
            # A previous process leaves no in-memory interests; expire only its named staging directories.
            known = {value["path"] for value in self.cache.values()} | {job.directory for job in self.jobs.values()}
            for path in self.temp.iterdir() if self.temp.is_dir() else ():
                if (
                    path not in known
                    and not path.is_symlink()
                    and path.is_dir()
                    and re.fullmatch(r"(?:[0-9a-f]{32}|cache-[0-9a-f]{64}(?:-[0-9a-f]{32})?)", path.name)
                    and time.time() - path.stat().st_mtime > CACHE_TTL
                ):
                    shutil.rmtree(path, ignore_errors=True)
            for key, job in list(self.jobs.items()):
                expired = job.finished_at is not None and now - job.finished_at > CACHE_TTL
                if job.state in ("complete", "failed", "cancelled") and (expired or job.workflow == workflow):
                    shutil.rmtree(job.directory, ignore_errors=True)
                    del self.jobs[key]

    def release(self, workflow: str):
        """Cancel outstanding work and release this browser workflow's cache interest."""
        with self.lock:
            self.released[workflow] = time.monotonic()
            if len(self.released) > 512:
                del self.released[next(iter(self.released))]
            for job in self.jobs.values():
                if job.workflow == workflow:
                    job.cancelled.set()
        self.reap(workflow)

    def execute(self, job: Generation):
        """Prepare CPU references independently, join queued motion, then run the agent."""
        process = None
        terminal_state = "failed"
        try:
            job.check_preparation_time()
            if job.error:
                raise ValueError(job.error)
            if job.analysis_workbench:
                if job.generation is None or job.resources is None:
                    raise ValueError("Audio analysis is unavailable.")
                job.generation.analyze()
                terminal_state = "complete"
                return
            if job.director:
                job.resources = job.director.prepare_resources(job.roots)
            elif job.cpu_context:
                values = context_inputs(job.context_graph, job.node_id, job.roots, defer_audio=bool(job.audio))
                job.settings = values.get("video_settings")
                job.resources = values.get("resources")
            else:
                job.wait_for_preparation()
            resources = job.resources or ResourceBundle()
            if not job.director or job.director.task == "refine":
                validate_bundle(resources)
            sources = []
            for role, items in (
                ("first_keyframe", (resources.first,)),
                ("last_keyframe", (resources.last,)),
                ("reference", resources.images + resources.videos + resources.audios),
            ):
                for item in items:
                    if item:
                        validate_workbench_source(job.roots, item)
                        sources.append({"role": role, "item": asdict(item)})
            media_key = hashlib.sha256(json.dumps([sources, PROCESSING], sort_keys=True).encode()).hexdigest()
            assets = self.restore_assets(job, media_key)
            predecessor = job.director.predecessor if job.director else None
            predecessors = job.director.predecessors if job.director else {}
            if assets is None or predecessor or predecessors:
                # Account for both each pending GPU motion still and its cache link.
                motion_reserve = 2 * MOTION_SAMPLE_LIMIT * IMAGE_LIMIT if job.queue_finished and not job.prepared.is_set() else 0
                payload = {
                    "directory": str(job.directory),
                    "roots": job.roots,
                    "resources": sources if assets is None else [],
                    "predecessors": {key: asdict(item) for key, item in predecessors.items()}
                    if predecessors
                    else ({"": asdict(predecessor)} if predecessor else {}),
                    "max_bytes": max(0, CACHE_LIMIT - self.used_bytes() - motion_reserve),
                }
                process = subprocess.Popen(
                    worker_command("workbench"),
                    cwd=ASSETS.parents[1],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    env=worker_environment(),
                )
                sent = False
                while True:
                    try:
                        stdout, stderr = process.communicate(json.dumps(payload) if not sent else None, timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        sent = True
                        job.check_preparation_time()
                if process.returncode:
                    if not job.generation or job.generation.cli:
                        logger.warning("Workbench media worker: %s", stderr[-4000:])
                    raise ValueError("selected media could not be prepared")
                staged = json.loads(stdout)
                if predecessor or predecessors:
                    job.motion = [asset for asset in staged if asset["role"] == "motion"]
                    active_tails = {asset["target"] for asset in job.motion}
                    for key in set(predecessors) - active_tails:
                        del predecessors[key]
                if assets is None:
                    assets = [asset for asset in staged if asset["role"] != "motion"]
                    self.store_assets(job, media_key, assets)
            job.wait_for_preparation()
            skills = skill_catalog(self.directory)
            staged_skill = job.directory / "skill"
            if job.director:
                director_context = job.director.stage(
                    staged_skill, skills, max(0, CACHE_LIMIT - self.used_bytes()), skill_catalog(self.directory, directors=True)
                )
            else:
                skill = skills.get(job.options["skill"])
                if skill is None:
                    raise ValueError("selected skill is unavailable")
                copy_documents(skill, staged_skill, CACHE_LIMIT - self.used_bytes())
            if predecessor and job.motion:
                try:
                    verify_director_video(job.roots, predecessor)
                except MotionFootageError:
                    for asset in job.motion:
                        (job.directory / asset["file"]).unlink()
                    job.motion.clear()
            manifest = job_context(job, assets + job.motion, resources)
            if job.director:
                manifest["director"] = director_context
            metadata = json.dumps(manifest, ensure_ascii=False).encode()
            if len(metadata) > 1024 * 1024:
                raise ValueError("The prepared context exceeds the single-task 1 MiB budget. Shorten notes or reduce the asset library.")
            self.enforce_budget()
            for item in resources.sources():
                validate_workbench_source(job.roots, item)
            job.check_preparation_time()
            if job.generation is None:
                raise ValueError("Generation is unavailable.")
            draft = job.generation.generate(manifest)
            if job.cancelled.is_set():
                raise ValueError("generation cancelled")
            job.draft = draft
            terminal_state = "complete"
        except Exception as error:
            if job.cancelled.is_set():
                logger.info("Workbench generation cancelled")
                job.error = "Audio analysis cancelled" if job.analysis_workbench else "generation cancelled"
                terminal_state = "cancelled"
            else:
                if not job.audio and (not job.generation or job.generation.cli):
                    logger.exception("Workbench generation failed")
                operation = "Audio analysis" if job.analysis_workbench else "Prompt generation"
                job.error = str(error) if isinstance(error, ValueError) else f"{operation} failed; see server logs."
        finally:
            if job.generation:
                job.generation.finish()
            job.cancelled.set()
            if process and process.poll() is None:
                process.kill()
                process.communicate()
            # A disconnected browser must not release the GPU preparation worker's guard.
            if job.queue_finished:
                while not job.queue_finished():
                    time.sleep(0.1)
            if job.taken:
                job.preparation_done.wait()
            shutil.rmtree(job.directory, ignore_errors=True)
            if job.generation:
                # Keep only owner-scoped progress and the validated draft for browser recovery.
                if job.director and job.director.task == "refine":
                    job.director_tail_frames = bool(job.motion)
                job.director = job.writer = job.resources = job.settings = job.motion_source = job.previous_prompt = job.queue_finished = (
                    None
                )
                job.audio = None
                job.motion = []
                job.graph, job.context_graph, job.roots, job.selection, job.options = {}, {}, {}, {}, {}
            job.finished_at = time.monotonic()
            job.state = terminal_state
            self.agents.finish_logs(job.state)
            self.agents.guard.release()

    def generate_cli(self, job: Generation, delivery: Delivery, deadline: float) -> str:
        """Expose just the current assignment and its guide for one fresh CLI process."""
        snapshot = delivery.mount
        if snapshot is None or snapshot.is_symlink() or not snapshot.resolve().is_relative_to(job.directory.resolve()):
            raise ValueError("The selected guide is unavailable.")
        inputs = job.directory / "inputs"
        guide = job.directory / "guide"
        with ExitStack() as cleanup:
            inputs.mkdir()
            cleanup.callback(shutil.rmtree, inputs)
            guide.mkdir()
            cleanup.callback(shutil.rmtree, guide)
            # Move the private staged files temporarily. A second set of cache entries
            # would double the byte reservation for a large library on every call.
            metadata = delivery.request.text.encode()
            if self.used_bytes() + len(metadata) > CACHE_LIMIT:
                raise ValueError("Workbench media cache capacity exceeded")
            (inputs / "context.json").write_bytes(metadata)
            for source in delivery.request.images:
                staged = source.rename(inputs / source.name)
                cleanup.callback(staged.rename, source)
            # Only this assignment's files enter the container. Restore them for retries and later segments.
            root = snapshot.resolve()
            for name in json.loads(metadata)["guide_documents"]:
                source = root / relative_path(name)
                if source.resolve() != source or not source.is_file():
                    raise ValueError("The selected guide is unavailable.")
                destination = guide / source.relative_to(root)
                destination.parent.mkdir(parents=True, exist_ok=True)
                staged = source.rename(destination)
                cleanup.callback(staged.rename, source)
            # Docker's fixed unprivileged UID can differ from the host owner's UID.
            for folder in (inputs, guide):
                folder.chmod(0o755)
                for path in folder.rglob("*"):
                    path.chmod(0o755 if path.is_dir() else path.stat().st_mode | 0o444)
            if job.cancelled.is_set() or time.monotonic() >= deadline:
                raise ValueError("Generation cancelled or timed out.")
            try:
                return self.agents.generate(job.options["agent"], inputs, guide, job.selection, job.cancelled, deadline)
            except TimeoutError as error:
                raise ValueError(f"Agent generation timed out after {GENERATION_TIMEOUT // 60} minutes.") from error

    def close(self):
        """Request cancellation; the owning workers retain their guards until exit."""
        with self.lock:
            for job in self.jobs.values():
                job.cancelled.set()
        self.agents.close()


_service: Optional[Workbench] = None


def initialize(directory: Path, temp: Path) -> Workbench:
    """Bind runtime paths at extension startup; tests supply temporary directories."""
    global _service
    if _service is None:
        _service = Workbench(directory, temp)
    return _service


def service() -> Workbench:
    """Return the initialized service, without creating directories at node import."""
    if _service is None:
        raise ValueError("Prompt Workbench service is unavailable")
    return _service


def motion_key(job: Generation, shape: Any, identity: str, indices: List[int]) -> str:
    """Key observations by their source graph, decoded tail and VAE identity."""
    inputs = {key: {k: v for k, v in entry.items() if k != "_meta"} for key, entry in job.graph.items() if key != job.node_id}
    return hashlib.sha256(
        json.dumps([inputs, list(shape), identity, indices, PROCESSING], sort_keys=True, default=str).encode()
    ).hexdigest()
