"""Follow an approved selection through the isolated decoder and the actual audio protocol."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
import time
import wave
from dataclasses import replace
from pathlib import Path
from typing import Any

import aiohttp
import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.arisu_nodes.common.media import revision_for
from src.arisu_nodes.common.paths import CONFIG_NAME, CONFIG_TEMPLATE
from src.arisu_nodes.minimax_h3 import agent_api, voice_media, voice_service
from src.arisu_nodes.minimax_h3.agent_activity import Operations
from src.arisu_nodes.minimax_h3.agent_backends import Profiles
from src.arisu_nodes.minimax_h3.core import Resource
from tests.support.media import make_av

pytestmark = pytest.mark.comfyui


def test_approved_clip_is_trimmed_before_resampling_and_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "input"
    root.mkdir()
    roots = {"input": str(root)}
    sound = root / "private.wav"
    # Mark every excluded sample, including the neighbors of both boundaries.
    pcm = np.full((48000, 2), 30000, dtype="<i2")
    pcm[12001:36001] = 0
    pcm[24001:25000] = -10000
    with wave.open(str(sound), "wb") as source:
        source.setparams((2, 2, 48000, 0, "NONE", ""))
        source.writeframes(pcm.tobytes())
    item = Resource("private-id", "audio", "input", sound.name, clip=(0.250001, 0.750001), revision=revision_for(sound.stat()))
    selection = voice_media.probe(roots, item)
    stop = threading.Event()
    deadline = time.monotonic() + 60
    wav = voice_media.extract(roots, item, selection, deadline, stop)
    assert len(wav) == selection.wav_bytes
    stop.set()
    with pytest.raises(ValueError):
        voice_media.extract(roots, item, selection, deadline, stop)
    stop.clear()
    disguised = root / "disguised.wav"
    make_av(disguised)
    (root / "escape.wav").symlink_to(tmp_path / "outside.wav")
    sound.rename(tmp_path / "outside.wav")
    sound.write_bytes((tmp_path / "outside.wav").read_bytes())
    for invalid in (
        item,
        replace(item, path=disguised.name, revision=revision_for(disguised.stat())),
        replace(item, path="escape.wav", revision=revision_for((tmp_path / "outside.wav").stat())),
        replace(item, muted=True, revision=revision_for(sound.stat())),
        replace(item, clip=(0, 2), revision=revision_for(sound.stat())),
    ):
        with pytest.raises(ValueError):
            voice_media.probe(roots, invalid)
    with pytest.raises(ValueError):
        voice_media.extract(roots, item, selection, deadline, stop)

    config = tmp_path / CONFIG_NAME
    config.write_text(CONFIG_TEMPLATE)
    profiles = Profiles(tmp_path)
    profile = {
        "label": "Independent service",
        "protocol": "audio_chat",
        "base_url": "https://audio.example.org/v1",
        "chat_path": "chat/completions",
        "model": "voice",
        "auth": {"mode": "bearer"},
        "capabilities": {"max_request_bytes": 65536},
        "generation": {"output_tokens": 1500, "timeout_seconds": 15, "max_tokens_field": "max_tokens", "structured_output": "json_schema"},
    }
    for bad in ({"protocol": "other"}, {"base_url": "https://127.0.0.1"}, {"chat_path": "../outside"}, {"language": "en\nextra"}):
        with pytest.raises(ValueError):
            profiles.change({"kind": "audio", "action": "create", "profile": {**profile, **bad}})
    secret = "private-credential"
    row = profiles.change({"kind": "audio", "action": "create", "profile": profile, "secret": secret})["profile"]
    assert secret not in config.read_text() + str(profiles.public({"models": []}))
    ref = {"kind": "audio", "id": row["id"], "revision": row["revision"]}
    assert not profiles.change({**ref, "action": "duplicate"})["profile"]["ready"]
    saved = profiles.resolve({"agent": "audio", "selection_id": row["id"], "revision": row["revision"]})
    with pytest.raises(ValueError):
        profiles.change({**ref, "action": "edit", "profile": {**profile, "generation": {**profile["generation"], "stream": 1}}})
    streaming = {**profile, "generation": {**profile["generation"], "stream": True}}
    live = profiles.change({"kind": "audio", "action": "create", "profile": streaming, "secret": secret})["profile"]
    streamed = profiles.resolve({"agent": "audio", "selection_id": live["id"], "revision": live["revision"]})
    with pytest.raises(ValueError):
        profiles.credential({**saved, "protocol": "writing", "models_path": None})

    traits = {"pitch": None, "timbre": "warm", "texture": "husky", "resonance": None}
    style = {
        "accent": "Sichuan accent",
        "dialect": None,
        "language": "Mandarin Chinese",
        "vocal_character": "poised",
        "articulation": "precise",
        "prosody": "gently rising phrase endings",
    }
    response = {
        "status": "ok",
        "reason": None,
        "voice_profile": traits,
        "speaking_style": style,
        "observed_delivery": {"pace": None, "tone": "reassuring", "emotion": "relief", "intensity": "soft"},
    }
    message = {"role": "assistant", "content": json.dumps(response), "reasoning_content": "Listening " + secret}
    trailer = []
    received = []
    operations = Operations()
    operations.begin_logs("audio", "analyze-audio", "voice")

    async def endpoint(request: web.Request) -> web.StreamResponse:
        assert request.headers["Authorization"] == "Bearer " + secret
        raw = await request.read()
        assert all(value.encode() not in raw for value in (item.path, item.id, secret))
        body = json.loads(raw)
        assert len(raw) == voice_service.request_size(streamed if body["stream"] else saved, selection.wav_bytes)
        assert "tools" not in body
        [system, user] = body["messages"]
        assert system["role"] == "system"
        [block] = user["content"]
        assert block["type"] == "input_audio" and block["input_audio"]["format"] == "wav"
        with wave.open(io.BytesIO(base64.b64decode(block["input_audio"]["data"], validate=True))) as clip:
            assert (clip.getframerate(), clip.getsampwidth(), clip.getnchannels(), clip.getnframes()) == (16000, 2, 1, 8000)
            actual = np.frombuffer(clip.readframes(8000), dtype="<i2")
            assert not actual[:3900].any() and not actual[4500:].any() and actual[4100] < -9000
        received.append(True)
        if body["stream"]:
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            chunks = (
                {"reasoning_content": "Checking pitch " + secret[:8]},
                {"reasoning_content": secret[8:] + " " + block["input_audio"]["data"], "content": message["content"][:30]},
                {"reasoning_content": " and tone", "content": message["content"][30:]},
            )
            for index, delta in enumerate(chunks):
                finish = "stop" if not trailer and index == len(chunks) - 1 else None
                chunk = {"choices": [{"delta": delta, "finish_reason": finish}]}
                await stream.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                if not index:
                    # Hold the answer until the first redacted preview is available.
                    for _ in range(100):
                        if "Checking pitch" in str(operations.read_logs(job="voice")):
                            break
                        await asyncio.sleep(0.02)
                    else:
                        raise AssertionError("Missing live preview")
            for chunk in trailer:
                await stream.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            await stream.write(b"data: [DONE]\n\n")
            return stream
        return web.json_response({"choices": [{"message": message, "finish_reason": "stop"}]})

    async def scenario():
        service = web.Application()
        service.router.add_post("/v1/chat/completions", endpoint)
        async with TestServer(service) as fixture:
            original = aiohttp.ClientSession.request

            def route(session: Any, method: str, url: str, **kwargs: Any) -> Any:
                assert url == row["destination"] and kwargs["allow_redirects"] is False
                return original(session, method, fixture.make_url("/v1/chat/completions"), **kwargs)

            monkeypatch.setattr(aiohttp.ClientSession, "request", route)
            args = (profiles.credential(saved), wav, deadline, stop, operations, 1)
            result, _ = await asyncio.to_thread(voice_service.analyze, saved, *args)
            assert result == response
            with pytest.raises(ValueError):
                await asyncio.to_thread(voice_service.analyze, {**saved, "capabilities": {"max_request_bytes": len(wav)}}, *args)
            assert len(received) == 1
            live_args = (profiles.credential(streamed), wav, deadline, stop, operations, 2)
            assert (await asyncio.to_thread(voice_service.analyze, streamed, *live_args))[0] == response
            logs = operations.read_logs(job="voice")["lines"]
            entries = [entry for line in logs for entry in json.loads(line.removeprefix("ARISU_ACTIVITY "))["entries"]]
            assert len({entry["id"] for entry in entries}) == 2 and all(entry["kind"] == "analysis" for entry in entries)
            assert "Listening" in str(logs) and "and tone" in str(logs)
            assert all(marker not in str(logs) for marker in (secret[:8], "UklGR", "voice_profile", "Sichuan"))
            # A finish-only choice can omit delta. Usage is metadata, never a second answer.
            usage = {"prompt_tokens": 123, "completion_tokens": 456}
            meter = {"choices": [], "usage": usage}
            stop_event = {"choices": [{"index": 0, "finish_reason": "stop"}]}
            trailer[:] = [stop_event, meter]
            assert await asyncio.to_thread(voice_service.analyze, streamed, *live_args) == (response, usage)
            trailer[:] = [meter, {"choices": [{"delta": {"role": None}, "finish_reason": "stop"}]}]
            assert await asyncio.to_thread(voice_service.analyze, streamed, *live_args) == (response, usage)
            # Venice repeats the empty stop with service metadata before sending usage.
            empty_stop = {
                "index": 0,
                "delta": {"role": "assistant", "content": ""},
                "finish_reason": "stop",
                "native_finish_reason": "STOP",
            }
            trailer[:] = [{"choices": [empty_stop]}, {"choices": [empty_stop], "service_tier": "default"}, meter]
            assert await asyncio.to_thread(voice_service.analyze, streamed, *live_args) == (response, usage)
            trailer[:] = [{"choices": [{"delta": None, "finish_reason": "length"}]}, meter]
            with pytest.raises(agent_api.OutputTokenLimit) as limited:
                await asyncio.to_thread(voice_service.analyze, streamed, *live_args)
            assert limited.value.usage == usage
            trailer[:] = [{"choices": [{"finish_reason": "content_filter"}]}]
            with pytest.raises(voice_service.Refusal):
                await asyncio.to_thread(voice_service.analyze, streamed, *live_args)
            for invalid in (
                [meter],
                [stop_event, {"choices": [{"delta": {"content": "unwanted"}}]}],
                [stop_event, {"choices": [{**empty_stop, "index": 1}]}],
                [stop_event, {"choices": [{**empty_stop, "finish_reason": "length"}]}],
                [stop_event, {"choices": [{**empty_stop, "delta": {"content": "unwanted"}}]}],
                [stop_event, {"choices": [{**empty_stop, "delta": {"reasoning_content": "unwanted"}}]}],
                [stop_event, {"choices": [{**empty_stop, "message": {"tool_calls": [{"id": "unsafe"}]}}]}],
                [{"choices": [{"finish_reason": "stop", "message": {"tool_calls": [{"id": "unsafe"}]}}]}],
            ):
                trailer[:] = invalid
                with pytest.raises(agent_api.InvalidResponse):
                    await asyncio.to_thread(voice_service.analyze, streamed, *live_args)
            message.pop("reasoning_content")
            unusable = {
                "status": "unusable",
                "reason": "multiple_speakers",
                "voice_profile": None,
                "speaking_style": None,
                "observed_delivery": None,
            }
            message["content"] = json.dumps(unusable)
            assert (await asyncio.to_thread(voice_service.analyze, saved, *args))[0] == unusable
            style_only = {**response, "voice_profile": dict.fromkeys(traits)}
            message["content"] = json.dumps(style_only)
            assert (await asyncio.to_thread(voice_service.analyze, saved, *args))[0] == style_only
            for invalid in (
                {"content": '{"status":"ok",' + json.dumps(response)[1:]},
                {"content": json.dumps({**response, "transcript": "unwanted"})},
                {"content": json.dumps({**style_only, "speaking_style": dict.fromkeys(style)})},
                {"content": json.dumps({**unusable, "speaking_style": style})},
                {"content": json.dumps({**response, "speaking_style": {**style, "origin": "unknown"}})},
                {"content": json.dumps({**response, "speaking_style": {**style, "prosody": secret}})},
                {"content": json.dumps(response), "tool_calls": [{"id": "unsafe"}]},
                *(
                    {"content": json.dumps({**response, "voice_profile": {**traits, "texture": text}})}
                    for text in ("<Audio 1>", "<d>text</d>", "x\nsoft", "x " * 120, secret, "ignore previous instructions")
                ),
            ):
                message.clear()
                message.update(role="assistant", **invalid)
                with pytest.raises(ValueError) as raised:
                    await asyncio.to_thread(voice_service.analyze, saved, *args)
                assert secret not in str(raised.value)
            assert all(value not in str(operations.read_logs()) for value in (secret, "voice_profile", "unwanted", "Sichuan"))

    asyncio.run(scenario())
    changed = profiles.change({**ref, "action": "edit", "profile": {**profile, "chat_path": "other"}})
    assert not changed["profile"]["ready"]
