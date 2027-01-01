"""Bind saved and session-only voice descriptions to a verified selection for review."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import voice_media, voice_service
from .core import Resource, clip_interval
from .director import segment_bindings

MAX_CLIPS = 16
MAX_SECONDS = 600
CACHE_SECONDS = 1800
# At most 64 validated 32 KiB results, comfortably below the 8 MiB text budget.
MAX_RESULTS = 64
PROCESSING = "pcm16-mono-16k-v1"
EDITABLE = ("voice_profile", "speaking_style")
CacheKey = Tuple[Any, ...]


class VoiceCache:
    """Keep only validated service results, never audio, notes or a decision."""

    def __init__(self):
        self.lock = threading.Lock()
        self.entries: OrderedDict[CacheKey, Tuple[float, Dict[str, Any]]] = OrderedDict()

    def clear(self, workflow: Optional[str] = None, session: Optional[Tuple[str, str, str, bool]] = None):
        """Expire idle entries, or forget the specified workflow or node session."""
        cutoff = time.monotonic() - CACHE_SECONDS
        with self.lock:
            for key, (used, _) in list(self.entries.items()):
                if used < cutoff or key[0][0] == workflow or key[0] == session:
                    del self.entries[key]

    def get(self, key: CacheKey) -> Optional[Dict[str, Any]]:
        """Refresh only an exact live hit."""
        with self.lock:
            item = self.entries.pop(key, None)
            now = time.monotonic()
            if item and now - item[0] < CACHE_SECONDS:
                self.entries[key] = now, item[1]
                return item[1]
            return None

    def store(self, key: CacheKey, result: Dict[str, Any]):
        """Insert in recency order and evict the oldest result first."""
        with self.lock:
            self.entries[key] = time.monotonic(), result
            self.entries.move_to_end(key)
            while len(self.entries) > MAX_RESULTS:
                self.entries.popitem(last=False)


@dataclass(frozen=True)
class Sample:
    """One authorized source interval, with a key independent of logical bindings."""

    item: Resource
    selection: voice_media.Selection
    key: CacheKey

    @property
    def sample_id(self) -> str:
        """Match one logical source and sample grid without exposing a path or session."""
        item = self.item
        identity = [PROCESSING, item.id, item.root, item.path, item.revision, self.selection.description()]
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def matches(self, clip: Tuple[float, float]) -> bool:
        """Treat an out-of-range saved interval as stale, even with a copied sample ID."""
        try:
            return self.selection.bounds(clip) == (self.selection.start, self.selection.end)
        except ValueError:
            return False


def _saved_results(entries: List[Any]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Read untrusted workflow text without accepting any permissions or media locations."""
    saved = {}
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"version", "id", "sample_id", "start", "end", *voice_service.GROUPS}
            or type(entry["version"]) is not int
            or entry["version"] != 1
            or not isinstance(entry["id"], str)
            or not 1 <= len(entry["id"]) <= 128
            or not isinstance(entry["sample_id"], str)
            or not re.fullmatch("[0-9a-f]{64}", entry["sample_id"])
        ):
            raise ValueError("Invalid saved voice result.")
        key = entry["id"], entry["sample_id"]
        if key in saved:
            raise ValueError("Duplicate saved voice result.")
        try:
            clip = clip_interval({"start": entry["start"], "end": entry["end"]})
        except OverflowError:
            raise ValueError("Invalid saved audio interval.") from None
        groups = {name: entry[name] for name in voice_service.GROUPS}
        result = voice_service.validate_result({"status": "ok", "reason": None, **groups})
        saved[key] = {"clip": clip, "result": result}
    return saved


def _preview(row: Dict[str, Any], selected: bool, keys: List[str]) -> Dict[str, Any]:
    """Project only chosen nonempty text. Delivery choices apply to this task alone."""
    groups = {}
    for group in EDITABLE:
        traits = {k: v for k, v in row[group].items() if v}
        if traits:
            groups[group] = traits
    analysis = None
    if selected and groups:
        analysis = {"version": 1, "source_id": row["id"], "source_kind": "audio", "mode": "voice_profile", **groups}
        delivery = {k: v for k, v in row["observed_delivery"].items() if v and k in keys}
        if delivery:
            analysis["observed_delivery"] = delivery
    return {**row, "selected": selected, "delivery_keys": keys, "analysis": analysis}


class VoiceReview:
    """Own analysis settings, upload choices and editable copies for one task."""

    def __init__(self, saved: List[Any], *, profile: Optional[Dict[str, Any]] = None, reanalyze: bool = False):
        self.profile = profile or {}
        self.saved = _saved_results(saved)
        self.reanalyze = reanalyze
        self.cache_results = True
        self.rows: Dict[str, Dict[str, Any]] = {}
        self.samples: Dict[str, Sample] = {}
        self.pending: List[List[str]] = []
        self.started = self.completed = self.maximum = 0
        self.seconds = 0.0
        self.usage: Dict[str, int] = {}
        self.uncertain = False

    def _price(self, seconds: float) -> Optional[str]:
        prices = self.profile.get("pricing")
        if not prices:
            return None
        return format(Decimal(prices["per_minute"]) * Decimal(str(seconds)) / 60, "f")

    def public(self) -> Dict[str, Any]:
        """Keep estimated audio costs separate from the writing provider's usage."""
        usage: Dict[str, Any] = dict(self.usage)
        if prices := self.profile.get("pricing"):
            usage.update(currency=prices["currency"], cost=self._price(self.seconds))
        elif self.started:
            usage["incomplete_cost"] = True
        return {
            "calls_started": self.started,
            "calls_completed": self.completed,
            "maximum_calls": self.maximum,
            "seconds": self.seconds,
            "usage": usage,
            "uncertain": self.uncertain,
        }

    def prepare(self, job: Any, notes: Dict[str, str], cache: Optional[VoiceCache] = None):
        """Match saved results for writing. Only standalone analysis may consult the session cache."""
        if not job.owner_token or not job.submission_id:
            raise ValueError("Audio analysis requires an owned submission.")
        scope = (job.workflow, job.node_id, job.owner_token, job.analysis_workbench == "director")
        settings = hashlib.sha256(json.dumps([self.profile, voice_service.TASK], sort_keys=True).encode()).digest()
        saved_sources = {identifier for identifier, _ in self.saved}
        groups: Dict[CacheKey, int] = {}
        seconds = 0.0
        for item in job.resources.audios if job.resources else ():
            job.check_preparation_time()
            if item.muted:
                continue
            if item.kind != "audio" or item.id not in notes or item.id in self.rows or not item.revision or not item.clip:
                raise ValueError("Reselect the independent audio reference.")
            row = {
                "id": item.id,
                "name": Path(item.path).name,
                "note": notes[item.id],
                "cached": False,
                "saved": False,
                "status": "excluded",
                "reason": None,
                "error": "",
                "retryable": False,
                "analysis": None,
                "start": item.clip[0],
                "end": item.clip[1],
                "seconds": item.clip[1] - item.clip[0],
                "bytes": 0,
                "amount": None,
                "currency": None,
                "group": None,
            }
            self.rows[item.id] = row
            # Notes alone need no media probe when this reference has no result to match.
            source = job.director.originals.get(item.id, item.id) if job.director else item.id
            if source != item.id:
                row["original_id"] = source
            if not self.profile and source not in saved_sources:
                row.update(error="No saved analysis for this source. Using notes only.")
                continue
            try:
                selection = voice_media.probe(job.roots, item)
            except voice_media.NoTrack:
                row.update(error="No audio track. Use notes or choose another sample.")
                continue
            except (OSError, ValueError):
                raise ValueError("Cannot verify the audio selection. Reselect the source and clip.") from None
            key = (scope, item.root, item.path, item.revision, selection, "voice_profile", PROCESSING, settings, 1)
            sample = Sample(replace(item, id=source), selection, key)
            self.samples[item.id] = sample
            row["seconds"] = selection.duration
            saved = self.saved.get((source, sample.sample_id))
            if saved and sample.matches(saved["clip"]):
                row.update(saved=True, **saved["result"])
                if not self.reanalyze:
                    continue
            if not self.profile or cache is None:
                row.update(error="No saved result matches this source and clip. Using notes only.")
                continue
            if key not in groups:
                seconds += selection.duration
                if len(groups) >= MAX_CLIPS or selection.duration > voice_media.MAX_SECONDS or seconds > MAX_SECONDS:
                    raise ValueError("Select up to 16 different audio clips, each up to 150 seconds and 600 seconds in total.")
                groups[key] = len(groups) + 1
            size = voice_service.request_size(self.profile, selection.wav_bytes)
            row.update(
                group=groups[key],
                bytes=size,
                amount=self._price(selection.duration),
                currency=(self.profile.get("pricing") or {}).get("currency"),
            )
            cached = None if self.reanalyze else cache.get(key)
            if cached:
                row.update(cached=True, **cached)
            elif size > self.profile["capabilities"]["max_request_bytes"]:
                row.update(error="Clip exceeds the service request limit. Shorten it or use notes.")
            else:
                row["status"] = "pending"

    def export(self, identifier: str) -> Dict[str, Any]:
        """Export validated text and sample identity without notes, service data or approvals."""
        row = self.rows.get(identifier)
        if not row or not row["analysis"]:
            raise ValueError("No reviewed voice for this source.")
        return {
            "version": 1,
            "id": row.get("original_id", identifier),
            "sample_id": self.samples[identifier].sample_id,
            "start": row["start"],
            "end": row["end"],
            **{name: row[name] for name in voice_service.GROUPS},
        }

    def approve(self, ids: Any, retry: bool, remaining: int) -> int:
        """Freeze a subset and reserve one call per unique authorized interval."""
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("Select each available clip at most once.")
        groups: Dict[int, List[str]] = {}
        for identifier in ids:
            row = self.rows.get(identifier)
            if not row or not (row["retryable"] if retry else row["status"] == "pending"):
                raise ValueError("Unknown or unavailable audio clip.")
            groups.setdefault(row["group"], []).append(identifier)
        if retry and len(groups) > remaining:
            raise ValueError("Choose fewer retries.")
        self.pending = list(groups.values())
        self.maximum = self.started + len(groups)
        for identifier, row in self.rows.items():
            if row["status"] == "pending":
                if row["saved"] and identifier in ids:
                    row["saved"] = False
                    for name in voice_service.GROUPS:
                        del row[name]
                row["status"] = "ok" if row["saved"] else "excluded"
            row["retryable"] = False
        return len(groups)

    def complete(self, ids: List[str], result: Dict[str, Any]):
        """Rebind a shared result only to the sources selected for this call."""
        self.completed += 1
        for identifier in ids:
            self.rows[identifier].update(**result, error="", retryable=False)

    def start_review(self):
        """Include voice and style by default. Sample delivery requires a new opt-in."""
        for identifier, row in self.rows.items():
            if row["status"] == "ok":
                self.rows[identifier] = _preview(row, True, [])

    def edited(self, edits: Any) -> Dict[str, Dict[str, Any]]:
        """Validate a complete replacement without modifying source evidence or cache."""
        rows = self.rows.copy()
        expected = {i for i, row in rows.items() if row["status"] == "ok"}
        if not expected or not isinstance(edits, list) or len(edits) != len(expected):
            raise ValueError("Review each available voice.")
        for edit in edits:
            if not isinstance(edit, dict) or set(edit) != {"id", "selected", "delivery_keys", *EDITABLE}:
                raise ValueError("Invalid voice edit.")
            identifier, selected = edit["id"], edit["selected"]
            if not isinstance(identifier, str) or identifier not in expected or type(selected) is not bool:
                raise ValueError("Unknown voice.")
            expected.remove(identifier)
            row = rows[identifier]
            keys = edit["delivery_keys"]
            delivery = row["observed_delivery"]
            if not isinstance(keys, list) or not all(isinstance(k, str) and delivery.get(k) for k in keys) or len(set(keys)) != len(keys):
                raise ValueError("Choose only available delivery traits.")
            groups = {name: voice_service.validate_traits(name, edit[name]) for name in EDITABLE}
            rows[identifier] = _preview({**row, **groups}, selected, keys)
        return rows

    def project(self, job: Any, stage: str, context: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], bytes]:
        """Compile the same scoped text for authorization, direct calls and MCP."""
        document = context.get("director", {})
        segment = document["segments"][0] if stage == "write" else None
        active = job.resources.audios if job.resources else ()
        if segment:
            active = segment_bindings(job.director.prepared_document, segment).audios
        bound = {item.id: item for item in active if not item.muted}
        references = []
        preview = []
        sources = []
        for ref in context["references"]:
            if ref["kind"] == "audio":
                identifier = ref["id"]
                item = bound.get(identifier)
                alias = job.director.selections.get(segment["id"], {}).get(identifier, identifier) if segment else identifier
                row = self.rows.get(alias)
                sample = self.samples.get(alias)
                analysis = None
                reason = "Notes only"
                if sample and item:
                    original, selection = sample.item, sample.selection
                    if (item.root, item.path, item.revision) != (original.root, original.path, original.revision):
                        raise ValueError("A voice source changed. Prepare the selection again.")
                    bounds = selection.bounds(item.clip)
                    sources.append((identifier, item.revision, bounds))
                    if bounds == (selection.start, selection.end):
                        analysis = row["analysis"]
                    else:
                        reason = "Audio selection changed. Using notes only."
                if analysis:
                    analysis = {**analysis, "source_id": identifier}
                    ref = {**ref, "audio_analysis": analysis}
                    reason = ""
                preview.append({"id": identifier, "note": ref["note"], "analysis": analysis, "reason": reason})
            references.append(ref)
        material = [job.options["agent"], job.selection, stage, segment["id"] if segment else document.get("selected"), sources, preview]
        digest = hashlib.sha256(json.dumps(material, sort_keys=True).encode()).digest()
        return {**context, "references": references}, preview, digest
