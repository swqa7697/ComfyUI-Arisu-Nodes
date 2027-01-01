"""Review, call accounting and cancellation for Workbench jobs."""

from __future__ import annotations

import asyncio
import io
import math
import re
import threading
import time
import uuid
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

from PIL import Image

from ..common.media import source_file
from . import agent_api, director_generation, voice_media, voice_service
from .agent_activity import AgentBusy, ApiActivity
from .agent_backends import GenerationRequest, GenerationResult
from .agent_budget import amount
from .agent_context import Delivery, compile_request
from .agent_docker import cli_selection
from .core import AGENT_IDS, CLIP_FRAME_STEP, FPS, frames_for_duration, min_masked_frames, writer_prompt
from .director import MAX_SEGMENTS, TAG

REVIEW_SECONDS = 300
MAX_RETRIES = 3
PREVIEW_BYTES = 16 * 1024 * 1024


def _expected(context: Dict[str, Any]) -> int:
    film = context["director"]["film"]
    target = re.fullmatch(
        r"\s*(\d+(?:\.\d+)?)\s*(min(?:utes?)?|m|s(?:ec(?:onds?)?)?)\s*", str(film.get("target_runtime", "")), re.IGNORECASE
    )
    if target:
        seconds = float(target[1]) * (60 if target[2].lower().startswith("m") else 1)
        if math.isfinite(seconds):
            # Estimate using the longest allowed clip and a typical 22-frame continuation.
            frames = frames_for_duration(film["max_seconds"])
            delivered = frames - CLIP_FRAME_STEP
            overlap = 22 if frames >= min_masked_frames(22) else 0
            additional = math.ceil((seconds * FPS - delivered) / max(1, delivered - overlap))
            return 1 + min(MAX_SEGMENTS, 1 + max(0, additional))
    return 1 + max(1, len(context["director"]["segments"]))


def _correction(stage: str, error: ValueError) -> str:
    """Translate a failed validation into a bounded, non-sensitive correction."""
    if isinstance(error, director_generation.InvalidBinding):
        return (
            "Check each binding. Include only asset_id and role. Copy asset_id exactly from director.library[].id, including hyphens. "
            "For images and video stills use assets[].resource_id. Never copy assets[].id or bind motion stills."
        )
    reason = str(error).lower()
    if "tag" in reason:
        return "Correct the media tags. Cite only assigned inputs, never image attachment IDs or unbound references."
    if "budget" in reason or "characters" in reason:
        return "Shorten the answer within the supplied limits and keep all required fields complete."
    if stage == "revise":
        return "Follow the revision schema and mode. Include each target ID exactly once, in film order. Suggest edits only outside the targets."
    if stage == "review":
        return "Check coverage, director.targets, director.suggestion_targets and the review schema."
    if stage in ("plan", "refine"):
        return "Check the complete design against the schema, IDs, timings, transitions, coverage, bindings and writer locks. Omit all prompts."
    return "Return exactly one text fence with the complete fields of the selected writer in order. Omit commentary and tool or reasoning records."


def dispatch(owner: Any, job: Any, request: GenerationRequest, body: Optional[bytes], deadline: float) -> GenerationResult:
    """Run one authorized interaction in the owning worker."""
    if job.options["agent"] == "native":
        return GenerationResult(owner.profiles.native.generate(owner.server, job, job.selection, request, deadline))
    key = owner.profiles.credential(job.selection)
    profile_test = request.stage == "test"
    activity = None if profile_test else ApiActivity(owner.agents, key, job.generation.started)
    return asyncio.run(agent_api.exchange(job.selection, key, body, deadline, job.cancelled, activity, profile_test=profile_test))


class GenerationJob:
    """A server-owned review can be consumed once. Only this job's worker can dispatch."""

    def __init__(self, owner: Any, job: Any):
        self.owner = owner
        self.job = job
        self.backend = job.options["agent"]
        self.cross_backend = bool(job.writer and job.writer[0]["agent"] != self.backend)
        self.director_role = (job.options, job.selection) if job.writer else None
        self.lock = threading.Condition()
        self.review: Optional[Dict[str, Any]] = None
        self.recompile: Optional[Callable[[], Delivery]] = None
        self.revised: Optional[Delivery] = None
        self.audio_usage: Optional[Dict[str, Any]] = None
        self.expires = 0.0
        self.deadline = float("inf")
        self.started = self.completed = self.maximum = self.retries = 0
        self.usage: Dict[str, Any] = {}
        self.costs: Dict[str, Decimal] = {}
        self.uncertain = False
        self.index = self.count = 0
        self.writers: List[Any] = []
        self.writer_tokens: List[int] = []
        self.writer_clip: Any = None
        self.preview_bytes = 0
        self.preview_cache: Dict[str, bytes] = {}

    @property
    def cli(self) -> bool:
        """Whether the active assignment uses a Docker CLI."""
        return self.backend in AGENT_IDS

    @property
    def remote(self) -> bool:
        """Whether the active assignment calls a remote profile."""
        return self.backend == "api"

    def _effort(self) -> Optional[str]:
        selection = self.job.selection
        if self.cli:
            return selection.get("effort") or None
        if self.remote:
            return selection["generation"].get("reasoning_effort")
        thinking = selection["options"].get("thinking")
        return None if thinking is None else "on" if thinking else "off"

    def public(self) -> Dict[str, Any]:
        """Expose counts and a current proposal, never intermediate drafts."""
        with self.lock:
            usage = dict(self.usage)
            if len(self.costs) == 1:
                currency, cost = next(iter(self.costs.items()))
                usage.update(currency=currency, cost=format(cost, "f"))
            elif self.costs:
                usage["costs"] = {currency: format(cost, "f") for currency, cost in self.costs.items()}
            value = {
                "backend": self.backend,
                "cross_backend": self.cross_backend,
                "phase": self.job.phase,
                "state": self.job.state,
                "segment_index": self.index,
                "segment_count": self.count,
                "calls_started": self.started,
                "calls_completed": self.completed,
                "maximum_calls": self.maximum,
                "usage": usage,
                "uncertain": self.uncertain,
            }
            if self.job.audio:
                value["audio"] = self.job.audio.public()
            elif self.audio_usage is not None:
                value["audio"] = self.audio_usage
            if self.job.cancelled.is_set() and self.job.finished_at is None:
                value["state"] = "cancelling"
            elif self.review:
                value["review"] = {**self.review, "expires_in": max(0, int(self.expires - time.monotonic()))}
            return value

    def _check(self):
        if self.job.cancelled.is_set():
            raise ValueError("Generation cancelled.")
        if time.monotonic() >= self.deadline:
            raise ValueError("Generation timed out.")
        if self.review and time.monotonic() >= self.expires:
            raise AgentBusy("Review expired. Start a new job.")

    def _current(self, *, before_dispatch: bool = True):
        """Recheck the binding and authorized sources before and after each interaction."""
        self._check()
        job = self.job
        if before_dispatch and job.audio:
            self._check_recipients()
        elif before_dispatch and not self.cli:
            try:
                current = self.owner.profiles.resolve(job.options)
            except (OSError, ValueError, TypeError, KeyError):
                raise AgentBusy("The selection is no longer available. Refresh Settings and generate again.") from None
            if current != job.selection:
                raise AgentBusy("The submitted selection changed. Generate again.")
        source = ""
        try:
            for item in job.resources.sources() if job.resources else ():
                source = item.id
                with source_file(job.roots, item):
                    pass
            source = ""
            if job.motion:
                if job.motion_source:
                    with source_file(job.roots, job.motion_source):
                        pass
                elif job.director:
                    job.director.check_predecessor(job.roots)
        except (OSError, ValueError, KeyError):
            label = f"Submitted asset {source}" if source and self.cli else "A submitted source"
            raise AgentBusy(label + " changed. Prepare the selection again.") from None
        self._check()

    def _check_recipients(self):
        """Check only the destinations reserved by the current operation."""
        job = self.job
        roles = [(job.options, job.selection)]
        if job.phase not in ("write", "review") and job.writer:
            roles.append(job.writer)
        for options, selection in roles:
            agent = options["agent"]
            try:
                if agent in AGENT_IDS:
                    if self.owner.agents.require_current_image(agent) != selection["image_id"]:
                        raise AgentBusy("The selected CLI image changed.")
                    current = cli_selection(self.owner.agents.status(), options)
                else:
                    current = self.owner.profiles.resolve(options)
            except (OSError, ValueError, TypeError, KeyError):
                raise AgentBusy("A selected service, model or CLI image is unavailable. Check Settings and prepare again.") from None
            if selection != current:
                raise AgentBusy("A selection changed. Start a new review.")

    def _begin(self):
        """Start the one shared deadline at the first approved interaction."""
        if self.job.generation_started is None:
            self.job.generation_started = time.monotonic()
            self.deadline = self.job.generation_started + self.owner.generation_timeout

    def _destination(self) -> str:
        if self.remote:
            return self.job.selection["base_url"] + "/" + self.job.selection["chat_path"]
        if self.cli:
            return self.backend.capitalize() + " CLI in Docker"
        return "This ComfyUI server"

    def _await_review(self, review: Dict[str, Any], retry: bool):
        """Release the managed loader before waiting for a one-shot decision."""
        self.writer_clip = None
        with self.lock:
            self.expires = min(self.deadline, time.monotonic() + REVIEW_SECONDS)
            self.job.state = "retry_available" if retry else "awaiting_revised_approval" if self.started else "awaiting_approval"
            self.review = review
            while self.review:
                self._check()
                self.lock.wait(0.2)
            self._check()

    def _audio_proposal(self, stage: str) -> Dict[str, Any]:
        """Snapshot an upload choice or a local result review, without writing permissions."""
        audio = self.job.audio
        proposal = {
            "stage": stage,
            "revision": uuid.uuid4().hex,
            "audio": [dict(row) for row in audio.rows.values()],
            "images": [],
        }
        if audio.profile:
            proposal.update(destination=audio.profile["base_url"] + "/" + audio.profile["chat_path"], model=audio.profile["model"])
        return proposal

    def _audio_upload_ready(self, ids: List[str]) -> bool:
        """Keep completed clips reviewable if the service changes between uploads."""
        self._current(before_dispatch=False)
        try:
            self._check_recipients()
        except AgentBusy:
            for identifier in ids:
                self.job.audio.rows[identifier].update(
                    status="excluded", error="Audio service changed or unavailable. Start a new analysis for this clip."
                )
            return False
        return True

    def analyze(self):
        """Analyze only approved clips and finish after the user reviews the results."""
        job, owner = self.job, self.owner
        audio = job.audio
        job.phase = "audio"
        self._current(before_dispatch=False)
        audio.prepare(job, job.options["reference_notes"], owner.voices)
        job.check_preparation_time()
        retry = False
        while any(row["retryable"] if retry else row["status"] == "pending" for row in audio.rows.values()):
            self._current(before_dispatch=False)
            self._await_review(
                {
                    **self._audio_proposal("audio"),
                    "remaining_retries": MAX_RETRIES - self.retries,
                    "reason": "Review failed clips. Earlier attempts may have been billed. Continue without uploading to use the other results."
                    if retry
                    else "",
                },
                retry,
            )
            for ids in audio.pending:
                if not self._audio_upload_ready(ids):
                    continue
                sample = audio.samples[ids[0]]
                with self.lock:
                    self._begin()
                try:
                    wav = voice_media.extract(job.roots, sample.item, sample.selection, self.deadline, job.cancelled)
                except voice_media.NoTrack:
                    for identifier in ids:
                        audio.rows[identifier].update(status="excluded", error="No audio in this selection. Using notes only.")
                    continue
                if not self._audio_upload_ready(ids):
                    del wav
                    continue
                key = owner.profiles.credential(audio.profile)
                with self.lock:
                    self._check()
                    if audio.started >= audio.maximum:
                        raise ValueError("Approved audio call limit reached.")
                    audio.started += 1
                    audio.seconds += sample.selection.duration
                group = audio.rows[ids[0]]["group"]
                owner.agents.log(f"[progress] Clip {group} · call {audio.started} of {audio.maximum}")
                try:
                    result, usage = voice_service.analyze(
                        audio.profile, key, wav, self.deadline, job.cancelled, owner.agents, audio.started
                    )
                except ValueError as error:
                    usage = error.usage if isinstance(error, agent_api.InvalidResponse) else None
                    refused = isinstance(error, voice_service.Refusal)
                    if refused:
                        message = "Audio service declined the clip."
                    elif isinstance(error, agent_api.OutputTokenLimit):
                        message = "The audio service reached its output token limit. Reasoning also counts toward this limit."
                    elif isinstance(error, agent_api.InvalidResponse):
                        # Only the transport's fixed diagnostics are safe for both Activity and the review.
                        message = str(error)
                    else:
                        message = "Audio analysis failed. Check the audio service and try again."
                    with self.lock:
                        audio.uncertain = True
                        self._check()
                        for identifier in ids:
                            audio.rows[identifier].update(
                                status="failed", error=message, retryable=not refused and self.retries < MAX_RETRIES
                            )
                    owner.agents.log("[error] " + message)
                else:
                    self._current(before_dispatch=False)
                    with owner.lock:
                        self._check()
                        if audio.cache_results:
                            owner.voices.store(sample.key, result)
                    with self.lock:
                        audio.complete(ids, result)
                finally:
                    del wav, key
                self._current(before_dispatch=False)
                with self.lock:
                    for name, count in (usage or {}).items():
                        audio.usage[name] = audio.usage.get(name, 0) + count
            retry = True
        audio.start_review()
        self._current(before_dispatch=False)
        self._await_review(self._audio_proposal("audio_result"), False)

    def review_audio(self, action: str, value: Dict[str, Any]) -> Dict[str, Any]:
        """Recompile a correction or verify a local save without dispatching or extending time."""
        with self.lock:
            audio = self.job.audio
            if (
                not audio
                or not self.review
                or self.review["revision"] != value.get("revision")
                or (not self.recompile and self.review["stage"] != "audio_result")
            ):
                raise AgentBusy("This voice review is no longer current.")
            self._current(before_dispatch=self.review["stage"] != "audio_result")
            if action == "check-audio":
                if set(value) != {"revision", "id"} or not isinstance(value["id"], str):
                    raise ValueError("No reviewed voice for this source.")
                return {"accepted": True, "result": audio.export(value["id"])}
            if set(value) != {"revision", "edits"}:
                raise ValueError("Invalid voice edits.")
            original = audio.rows
            audio.rows = audio.edited(value["edits"])
            try:
                if self.recompile:
                    revised = self.recompile()
                    self._body(revised)
                    proposal = self._proposal(revised, 1, self.review["reason"])
                else:
                    revised = None
                    proposal = self._audio_proposal("audio_result")
                self._check()
            except BaseException:
                audio.rows = original
                raise
            self.revised, self.review = revised, proposal
            return {"review": {**proposal, "expires_in": max(0, int(self.expires - time.monotonic()))}}

    def decide(self, action: str, value: Dict[str, Any]):
        """Consume only the current owner-authorized, unexpired revision."""
        with self.lock:
            retry = self.job.state == "retry_available"
            if not self.review or value.get("revision") != self.review["revision"] or action != ("retry" if retry else "approve"):
                raise AgentBusy("This review is no longer current.")
            if self.review["stage"] == "audio":
                if set(value) != {"revision", "audio_ids"}:
                    raise ValueError("Select audio sources for this review.")
                self._current(before_dispatch=bool(value["audio_ids"]))
                count = self.job.audio.approve(value["audio_ids"], retry, MAX_RETRIES - self.retries)
                if retry:
                    self.retries += count
            elif self.review["stage"] == "audio_result":
                self._current(before_dispatch=False)
                if set(value) != {"revision"}:
                    raise ValueError("Finish the reviewed analysis without authorizing more calls.")
            else:
                self._current()
                limit = value.get("maximum_calls")
                if (
                    set(value) != {"revision", "maximum_calls"}
                    or type(limit) is not int
                    or not self.started < limit <= self.review["calls"]["maximum"]
                ):
                    raise ValueError("Choose a call limit within the reviewed scope.")
                self.maximum = limit
            self.review = None
            self.preview_cache.clear()
            self.preview_bytes = 0
            self.job.state = "generating"
            self.lock.notify_all()

    def thumbnail(self, identifier: str) -> bytes:
        """Render only a current reviewed attachment from the private staging area."""
        with self.lock:
            if not self.review or not any(item["id"] == identifier for item in self.review["images"]):
                raise ValueError("Unknown preview.")
            self._current(before_dispatch=False)
            if identifier not in self.preview_cache:
                path = self.job.directory / (identifier + ".webp")
                if path.is_symlink():
                    raise ValueError("Unavailable preview.")
                output = io.BytesIO()
                with Image.open(path, formats=["WEBP"]) as image:
                    image.thumbnail((224, 224))
                    image.save(output, format="WEBP", quality=65)
                if output.tell() + self.preview_bytes > PREVIEW_BYTES:
                    raise ValueError("Preview limit reached.")
                self.preview_cache[identifier] = output.getvalue()
                self.preview_bytes += output.tell()
            return self.preview_cache[identifier]

    def _wait(
        self, delivery: Delivery, expected: int, reason: str = "", *, retry: bool = False, segments: Optional[List[Dict[str, Any]]] = None
    ):
        self._current()
        self._await_review(self._proposal(delivery, expected, reason, retry=retry, segments=segments), retry)

    def _proposal(
        self, delivery: Delivery, expected: int, reason: str, *, retry: bool = False, segments: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        selection = self.job.selection
        prices = selection.get("pricing")
        limits = selection.get("capabilities", {})
        remaining = expected - self.started
        output = selection.get("generation", {}).get("output_tokens")
        cost = None
        inputs = delivery.tokens * remaining
        if delivery.request.stage == "write":
            if segments:
                inputs = sum(self.writer_tokens)
            elif retry:
                # The failed writer and the still-approved suffix can have different guides and image counts.
                inputs = delivery.tokens + sum(self.writer_tokens[self.index : self.index + remaining - 1])
        if prices:
            cost = {
                "pricing": prices,
                "currency": prices["currency"],
                "lower_amount": amount(prices, inputs, 0),
                "amount": amount(prices, inputs, output * remaining),
            }
        proposal = {
            "revision": uuid.uuid4().hex,
            "destination": self._destination(),
            "model": selection["model"],
            "effort": self._effort(),
            "stage": delivery.request.stage,
            "documents": list(delivery.documents),
            "images": delivery.images,
            "prepared": delivery.prepared,
            "max_images": limits.get("max_images"),
            "calls": {"expected": expected, "maximum": expected},
            "estimate": cost,
            "reason": reason,
            "notes": delivery.notes,
            "previous_prompt": delivery.previous,
            "warnings": delivery.warnings,
            "segments": segments or [],
            "input_tokens": None if self.cli else math.ceil(inputs / remaining),
            "output_tokens": output,
            "context_tokens": limits.get("context_tokens"),
        }
        if self.job.audio:
            if self.recompile:
                proposal["audio"] = list(self.job.audio.rows.values())
                if not proposal["audio"]:
                    proposal["warnings"] = [*delivery.warnings, "No eligible standalone audio. Using notes only."]
            elif not segments:
                proposal["audio_preview"] = delivery.audio
        return proposal

    def _body(self, delivery: Delivery) -> Optional[bytes]:
        return agent_api.payload(self.job.selection, delivery.request) if self.remote else None

    def prepare_writers(self, contexts: List[Dict[str, Any]]):
        """Disclose the exact approved documents and retained images after outline selection."""
        # The validated outline is final. Keep the original job identity, deadline,
        # cancellation and owner while switching to the frozen writer.
        with self.lock:
            if self.job.writer:
                self.job.options, self.job.selection = self.job.writer
                self.backend = self.job.options["agent"]
            self.count = len(contexts)
            self.job.phase = "write"
        if self.cli and not self.cross_backend and not self.job.audio:
            return
        self._current()
        images = {}
        documents = {}
        segments = []
        warnings = set()
        original = set()
        notes = False
        total = 0
        for context in contexts:
            self._check()
            delivery = compile_request(self.job, "write", context, None)
            self._body(delivery)
            self.writers.append(delivery.scope())
            self.writer_tokens.append(delivery.tokens)
            original.update(item["id"] for item in context["assets"])
            images.update({item["id"]: item for item in delivery.images})
            documents.update(delivery.documents)
            warnings.update(delivery.warnings)
            notes |= delivery.notes
            total += delivery.tokens
            segment = context["director"]["segments"][0]
            segments.append(
                {
                    "id": segment["id"],
                    "skill": segment["skill"],
                    **({"audio": delivery.audio} if self.job.audio else {}),
                    "prepared": delivery.prepared,
                    "selected": len(delivery.images),
                    "images": [item["id"] for item in delivery.images],
                }
            )
        combined = Delivery(
            request=delivery.request,
            documents=documents,
            images=list(images.values()),
            prepared=len(original),
            tokens=math.ceil(total / self.count),
            notes=notes,
            previous=False,
            warnings=sorted(warnings),
            system_digest=delivery.system_digest,
        )
        self._wait(
            combined,
            self.started + self.count,
            "Review the validated sequence and its writers." + ("" if self.cli else " Token estimates exclude future prose."),
            segments=segments,
        )

    def _record(self, usage: Optional[Dict[str, int]]):
        prices = self.job.selection.get("pricing")
        with self.lock:
            if self.remote and (not prices or usage is None):
                self.usage["incomplete_cost"] = True
            if usage is None:
                return
            for key, value in usage.items():
                self.usage[key] = self.usage.get(key, 0) + value
            if prices:
                currency = prices["currency"]
                charge = Decimal(amount(prices, usage["prompt_tokens"], usage["completion_tokens"]))
                self.costs[currency] = self.costs.get(currency, Decimal(0)) + charge

    def invoke(
        self,
        stage: str,
        context: Dict[str, Any],
        validate: Callable[[str, List[Dict[str, Any]]], Any],
        *,
        schema: Optional[Dict[str, Any]] = None,
        segment_index: int = 0,
        segment_count: int = 0,
    ) -> Any:
        """Retain accepted steps on the worker stack and retry only this step on approval."""
        job = self.job
        with self.lock:
            if stage == "review":
                self.writer_clip = None
                if self.director_role:
                    job.options, job.selection = self.director_role
                    self.backend = job.options["agent"]
            job.phase = stage
            self.index, self.count = segment_index, segment_count

        def compile_current() -> Delivery:
            return compile_request(job, stage, context, schema)

        reason = ""
        try:
            delivery = compile_current()
            body = self._body(delivery)
        except ValueError:
            if self.started or not job.audio or not any(row.get("analysis") for row in job.audio.rows.values()):
                raise
            # Let the owner reduce traits when the base request fits but the merged one does not.
            for row in job.audio.rows.values():
                if row["analysis"]:
                    row.update(analysis=None, selected=False)
            delivery = compile_current()
            body = self._body(delivery)
            reason = "The voice descriptions exceeded the request budget. Select fewer traits and update the preview."

        if not self.started:
            if job.audio:
                self.recompile = compile_current
                if job.director:
                    reason += " Writer requests will be reviewed separately."
                self._wait(delivery, 1, reason.strip())
                self.recompile = None
                if self.revised:
                    delivery, self.revised = self.revised, None
                    body = self._body(delivery)
            else:
                job.check_preparation_time()
                if self.cli:
                    self.maximum = 1
                    job.state = "generating"
                elif job.writer or stage == "revise":
                    self._wait(delivery, 1, "Review the director call. Writer requests will be reviewed separately.")
                else:
                    self._wait(delivery, _expected(context) if stage == "plan" else 2 if stage == "refine" else 1)
        elif stage == "write":
            if self.cli and not self.writers and not job.audio:
                if self.index == 1:
                    self.maximum = self.started + self.count
            elif not 1 <= self.index <= len(self.writers) or self.writers[self.index - 1] != delivery.scope():
                raise ValueError("The segment material changed after review.")
        elif stage == "review":
            grouped = context["director"].get("grouped", False)
            if self.cli and not self.cross_backend and not job.audio and not grouped:
                self.maximum = self.started + 1
            else:
                reason = (
                    "Full review exceeds the input limit. Review this group with its adjacent segments and shared rules."
                    if grouped
                    else "The Director will check the revised prompts in the full film for consistency."
                )
                self._wait(delivery, self.started + 1, reason)
        unit = "CLI task" if self.cli else "call"
        limit = 1 + MAX_SEGMENTS + MAX_RETRIES + (len(job.director.targets) if stage == "review" else 0)
        while True:
            if self.started >= self.maximum:
                self._wait(delivery, self.started + 1, f"The approved {unit} limit was reached. Review this additional {unit}.")
            self._current()
            with self.lock:
                self._check()
                if self.started >= min(self.maximum, limit):
                    raise ValueError("Approved call limit reached.")
                self._begin()
                self.started += 1
            effort = self._effort()
            role = self.backend + (f" · {effort}" if effort else "")
            self.owner.agents.log(f"[progress] {stage} · {role} · {unit} {self.started} of {self.maximum} · {len(delivery.images)} images")
            result = None
            try:
                if self.cli:
                    result = GenerationResult(self.owner.generate_cli(job, delivery, self.deadline))
                else:
                    result = dispatch(self.owner, job, delivery.request, body, self.deadline)
                self._record(result.usage)
                self._current(before_dispatch=False)
                accepted = validate(result.text, delivery.images)
            except AgentBusy:
                raise
            except ValueError as error:
                if isinstance(error, agent_api.InvalidResponse):
                    self._record(error.usage)
                if self.remote and result is None:
                    self.uncertain = True
                self._check()
                if self.cli and not job.owner_token:
                    # Older CLI clients cannot approve extra calls.
                    raise
                if self.retries >= MAX_RETRIES or "refus" in str(error).lower() or "declined" in str(error).lower():
                    raise
                self.retries += 1
                if result is not None:
                    # Only fixed host instructions may enter a retry. Never echo provider text or errors.
                    hint = _correction(stage, error)
                    revised = compile_request(job, stage, {**context, "retry_feedback": hint}, schema)
                    if revised.scope() != delivery.scope():
                        raise ValueError("The assignment changed before retry.")
                    delivery = revised
                    body = self._body(delivery)
                reason = (f"Segment {self.index} of {self.count}. " if self.index else "") + str(error)
                # Only the failed step consumes a new call. Previously approved writers
                # keep their original scopes and the remainder of their call allowance.
                remaining = max(0, self.maximum - self.started) if stage == "write" else 0
                if remaining:
                    reason += f" Retry once, then continue with {remaining} remaining writer{'s' if remaining != 1 else ''}."
                self._wait(delivery, self.started + 1 + remaining, reason, retry=True)
                continue
            self.completed += 1
            return accepted

    def generate(self, context: Dict[str, Any]) -> str:
        """Publish only a complete validated result for the submitted snapshot."""
        if self.job.audio:
            notes = {row["id"]: row["note"] for row in context["references"] if row["kind"] == "audio"}
            self.job.audio.prepare(self.job, notes)
            self.job.check_preparation_time()
            self.job.audio.start_review()
        if self.job.director:
            prepare = self.prepare_writers if self.job.audio or self.job.writer or not self.cli else None
            draft = director_generation.generate(self.job, context, self.invoke, prepare_writers=prepare)
        else:

            def standalone(text: str, _images: List[Dict[str, Any]]) -> str:
                prompt = writer_prompt(text, self.job.options["skill"])
                if any(tag[0] not in context["hybrid_tags"] for tag in TAG.finditer(prompt)):
                    raise ValueError("Invalid media tag. Use only numbered slots from hybrid_tags.")
                return prompt

            draft = self.invoke("prompt", context, standalone)
        self._current(before_dispatch=False)
        return draft

    def finish(self):
        """Discard review and token material even on expiry or cancellation."""
        with self.lock:
            self.review = None
            self.preview_cache.clear()
            self.recompile = self.revised = None
            self.director_role = None
            if self.job.audio:
                self.audio_usage = self.job.audio.public()
            self.writers.clear()
            self.writer_tokens.clear()
            self.writer_clip = None
