"""Inspect independent audio headers and extract approved intervals in a supervised CPU worker."""

from __future__ import annotations

import io
import json
import math
import subprocess
import sys
import threading
import time
import wave
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import Any, Dict, Mapping, Optional, Tuple, Union

import av

from ..common.media import open_media, origin_for, source_file, streams
from ..worker import worker_command, worker_environment
from .core import Resource, clip_interval, media_kind
from .media import stream_duration

RATE = 16_000
MAX_SECONDS = 150
CHUNK = 16_384
NO_COVERAGE = 3


class NoTrack(ValueError):
    """No audio is available for analysis."""


def _bounds(clip: Tuple[float, float], duration: float, rate: int) -> Tuple[int, int]:
    start, end = clip_interval({"start": clip[0], "end": clip[1]}, duration)
    first, last = math.ceil(Fraction(str(start)) * rate), math.ceil(Fraction(str(end)) * rate)
    if last <= first:
        raise ValueError("The selected clip contains no samples.")
    return first, last


@dataclass(frozen=True)
class Selection:
    """Exact stream and sample boundaries relative to the audio presentation origin."""

    stream: int
    origin: Fraction
    rate: int
    channels: int
    source_duration: float
    start: int
    end: int

    def bounds(self, clip: Tuple[float, float]) -> Tuple[int, int]:
        """Map a later binding to the same half-open sample grid."""
        return _bounds(clip, self.source_duration, self.rate)

    @property
    def duration(self) -> float:
        """Duration of the selected source samples in seconds."""
        return (self.end - self.start) / self.rate

    @property
    def wav_bytes(self) -> int:
        """PCM samples on the target grid plus the canonical WAV header."""
        return 44 + 2 * math.ceil(Fraction((self.end - self.start) * RATE, self.rate))

    def description(self) -> Dict[str, Any]:
        """Serialize the exact rational origin for comparison in the worker."""
        return {**asdict(self), "origin": str(self.origin)}


def _selection(container: av.container.InputContainer, item: Resource) -> Selection:
    video, audio = streams(container)
    if video is not None:
        raise ValueError("Video soundtracks cannot be analyzed.")
    if audio is None:
        raise NoTrack("No audio track.")
    rate = audio.rate
    channels = len(audio.layout.channels)
    if not rate or not 4000 <= rate <= 384_000 or not 1 <= channels <= 8 or not audio.time_base:
        raise ValueError("Unsupported audio sample rate or channel count.")
    duration = stream_duration(container, audio, packets_only=True)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("A finite audio duration is required.")
    first, last = _bounds(item.clip, duration, rate)
    return Selection(audio.index, origin_for(audio), rate, channels, duration, first, last)


def probe(roots: Mapping[str, str], item: Resource) -> Selection:
    """Check headers and packet timing without decoding a clip before upload consent."""
    if item.kind != "audio" or item.muted or not item.clip or not item.revision or media_kind(item.path) not in ("audio", "video"):
        raise ValueError("Select an active standalone audio clip.")
    try:
        with source_file(roots, item) as source, open_media(source) as container:
            return _selection(container, item)
    except (av.FFmpegError, EOFError, OverflowError, ZeroDivisionError):
        raise ValueError("Unable to verify the selected audio.") from None


def _part(frame: av.AudioFrame, offset: Optional[int], length: int) -> av.AudioFrame:
    """Copy only selected samples, or generate silence in the decoder's native format."""
    part = av.AudioFrame(format=frame.format.name, layout=frame.layout.name, samples=length)
    part.sample_rate = frame.sample_rate
    stride = frame.format.bytes * (1 if frame.format.is_planar else len(frame.layout.channels))
    for source, target in zip(frame.planes, part.planes, strict=True):
        if offset is None:
            target.update(bytes([128 if frame.format.name in ("u8", "u8p") else 0]) * (length * stride))
        else:
            target.update(memoryview(source)[offset * stride : (offset + length) * stride])
    return part


def _decode(container: av.container.InputContainer, selection: Selection) -> bytes:
    """Trim on the original sample grid before mixing and resampling, including timestamp gaps."""
    if selection.duration > MAX_SECONDS:
        raise ValueError("Shorten the selected clip.")
    audio = container.streams[selection.stream]
    origin, rate = selection.origin, selection.rate
    # Allow decoder preroll for compressed audio. No preroll samples enter the resampler.
    seek = origin + max(0, Fraction(selection.start, rate) - 1)
    container.seek(int(seek / audio.time_base), stream=audio, backward=True)
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    pcm = bytearray()
    expected = selection.wav_bytes - 44

    def append(frame: av.AudioFrame, count: int, offset: Optional[int] = None):
        while count > 0:
            length = min(count, CHUNK)
            for converted in resampler.resample(_part(frame, offset, length)):
                size = min(expected - len(pcm), 2 * converted.samples)
                pcm.extend(memoryview(converted.planes[0])[:size])
            count -= length
            if offset is not None:
                offset += length

    cursor = selection.start
    last_frame = None
    for frame in container.decode(audio):
        if (
            frame.pts is None
            or not frame.time_base
            or frame.sample_rate != rate
            or len(frame.layout.channels) != selection.channels
            or frame.samples > 262144
        ):
            raise ValueError("Unsupported audio frame.")
        position = round((frame.pts * frame.time_base - origin) * rate)
        if position >= selection.end:
            if last_frame is None:
                raise NoTrack("The selection lies in an audio timestamp gap.")
            break
        left, right = max(cursor, position), min(selection.end, position + frame.samples)
        if right > left:
            append(frame, left - cursor)
            append(frame, right - left, left - position)
            cursor, last_frame = right, frame
            if cursor == selection.end:
                break
    if last_frame is None:
        raise ValueError("The selected clip has no audio coverage.")
    # Pad with silence to drain the finite resampling filter even on very short clips.
    append(last_frame, selection.end - cursor + 1024)
    if len(pcm) != expected:
        raise ValueError("Unable to resample the complete selection.")
    return _wav(pcm)


def _wav(pcm: Union[bytes, bytearray]) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", ""))
        wav.writeframes(pcm)
    return buffer.getvalue()


def silent_sample() -> bytes:
    """Create one second of silence for a confirmed settings test without reading any media."""
    return _wav(bytes(2 * RATE))


def main():
    """Accept one fixed parent request and return only the approved WAV on stdout."""
    payload = json.loads(sys.stdin.buffer.read(1024 * 1024))
    item = Resource(**payload["item"])
    with source_file(payload["roots"], item) as source, open_media(source) as container:
        selection = _selection(container, item)
        if selection.description() != payload["selection"]:
            raise ValueError("Audio selection changed.")
        try:
            sys.stdout.buffer.write(_decode(container, selection))
        except NoTrack:
            raise SystemExit(NO_COVERAGE) from None


def extract(roots: Mapping[str, str], item: Resource, selection: Selection, deadline: float, cancelled: threading.Event) -> bytes:
    """Wait for the isolated decoder to exit on every path. Keep audio off disk."""

    def check():
        if cancelled.is_set() or time.monotonic() >= deadline:
            raise ValueError("Audio extraction cancelled or timed out.")

    check()
    if selection.duration > MAX_SECONDS or item.kind != "audio" or item.muted or not item.revision:
        raise ValueError("Select an active audio clip up to 150 seconds.")
    payload = {"roots": {item.root: roots[item.root]}, "item": asdict(item), "selection": selection.description()}
    data = json.dumps(payload).encode()
    with subprocess.Popen(
        worker_command("voice"),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=worker_environment(),
    ) as worker:
        try:
            while True:
                check()
                try:
                    wav, _ = worker.communicate(data, timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    data = None
            check()
            if worker.returncode == NO_COVERAGE:
                raise NoTrack("The selected clip has no audio coverage.")
            if worker.returncode or len(wav) != selection.wav_bytes:
                raise ValueError("Cannot extract the selected audio. Reselect the source and clip.")
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.communicate()
    with source_file(roots, item):
        return wav
