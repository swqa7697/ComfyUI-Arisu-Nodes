"""Workbench execution and media boundaries, with no live files, accounts or GPU."""

from __future__ import annotations

import hashlib
import importlib
import json
import shutil
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Tuple

import pytest
import torch
from comfy.nested_tensor import NestedTensor
from PIL import Image
from safetensors.torch import save_file

from src.arisu_nodes.common.media import MediaRef, revision_for
from src.arisu_nodes.minimax_h3 import (
    agent_api,
    agent_generation,
    agent_instructions,
    director_generation,
    media,
    nodes,
    workbench,
    workbench_execution,
)
from src.arisu_nodes.minimax_h3.agent_budget import InputBudgetExceeded, retained, token_estimate
from src.arisu_nodes.minimax_h3.agent_context import compile_request
from src.arisu_nodes.minimax_h3.core import Resource, ResourceBundle, VideoSettings, preparation_graph, workbench_options
from src.arisu_nodes.minimax_h3.director_task import DirectorTask
from src.arisu_nodes.minimax_h3.workbench import Generation, Workbench, job_context, skill_catalog
from src.arisu_nodes.minimax_h3.workbench_context import context_inputs
from src.arisu_nodes.minimax_h3.workbench_media import stage
from tests.support.media import make_audio, make_av, make_video
from tests.support.workbench import cli_image, h3_prompt
from tests.support.workers import assert_worker_isolated, poison_parent

pytestmark = pytest.mark.comfyui


def inputs(**kwargs: Any) -> Dict[str, Any]:
    return {
        "agent": "codex",
        "skill": "bundled:with-ref",
        "context_length": "22",
        "audio_context_length": 24,
        "reference_notes": "{}",
        "trigger_words": "",
        "requirements": "",
        "finalized_prompt": "original prompt",
        **kwargs,
    }


def test_workbench_plain_string_first_clip_and_phase_aligned_tail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    owner = Workbench(tmp_path / "user", tmp_path / "temp")
    monkeypatch.setattr(workbench, "_service", owner)
    monkeypatch.setattr(nodes, "_resource_roots", lambda: {"input": str(tmp_path)})
    node = nodes.ArisuMiniMaxH3PromptWorkbench

    class Vae:
        calls = 0

        def decode(self, latent: torch.Tensor) -> torch.Tensor:
            self.calls += 1
            steps = latent.shape[2]
            start = int(latent[0, 0, 0, 0, 0])
            assert steps <= 37 and start % 5 == 0
            length = (steps - 2) // 5 * 17 + 5
            # Encode the position in the previous clip as a grayscale pixel.
            pixels = (torch.arange(length) + start // 5 * 17) / 255
            return pixels[:, None, None, None].expand(length, 4, 4, 3).unsqueeze(0)

    def source(steps: int) -> Dict[str, Any]:
        return {"samples": [torch.arange(steps).view(1, 1, steps, 1, 1).expand(1, 1, steps, 2, 2), object()]}

    vae = Vae()
    latent = source(57)  # 192 decoded frames.
    # Ordinary execution never asks for dependencies or decodes even supplied tensors.
    assert node.check_lazy_status() == []
    assert node.execute(**inputs(context_latent=latent, vae=vae)).result == ("original prompt",)
    for backend in ("api", "native"):
        assert node.execute(**inputs(agent=backend, selection_id="removed", context_latent=latent, vae=vae)).result == ("original prompt",)
    assert vae.calls == 0 and not owner.jobs

    # Generate must select the same predecessor as a normal render, including no file at clip one.
    index_node = nodes.ArisuMiniMaxH3MotionContextClipIndex
    for number, previous in ((1, 0), (4, 3), (9999, 9998)):
        assert index_node.execute(number).result == (number, previous)
        graph = {
            "w": {"class_type": "ArisuMiniMaxH3PromptWorkbench", "inputs": {"context_latent": ["l", 0], "vae": ["v", 0]}},
            "v": {"class_type": "VAELoader", "inputs": {}},
            "l": {"class_type": "MiniMaxH3MotionContextLoadLatent", "inputs": {"clip_index": ["index", 1]}},
            "index": {"class_type": "ArisuMiniMaxH3MotionContextClipIndex", "inputs": {"clip_number": number}},
            "save": {"class_type": "MiniMaxH3MotionContextSaveLatent", "inputs": {"clip_index": ["index", 0]}},
        }
        preparation = preparation_graph(graph, "w")
        assert set(preparation) == {"w", "l", "v"}
        assert preparation["l"]["inputs"]["clip_index"] == previous
        assert graph["l"]["inputs"]["clip_index"] == ["index", 1]
        # Resolve a linked number before pruning so neither producer enters the queue.
        graph["index"]["inputs"]["clip_number"] = ["n", 0]
        graph["n"] = {"class_type": "PrimitiveInt", "inputs": {"value": number}}
        preparation = preparation_graph(graph, "w")
        assert set(preparation) == {"w", "l", "v"}
        assert context_inputs(preparation, "l", {}, ("clip_index",)) == {"clip_index": previous}
        graph["l"]["inputs"]["clip_index"] = ["index", 0]
        assert preparation_graph(graph, "w")["l"]["inputs"]["clip_index"] == number
    for invalid in (0, -1, 10000, True, 1.5, "1"):
        with pytest.raises(ValueError, match="clip_number"):
            index_node.execute(invalid)

    # Integer outputs of existing CPU settings graphs stay usable as loader indices.
    graph["settings"] = {
        "class_type": "ArisuMiniMaxH3VideoSettings",
        "inputs": {"aspect_ratio": "1:1 (Square)", "megapixels": 1.0, "duration": 5.0, "advertise_settings": False},
    }
    graph["l"]["inputs"]["clip_index"] = ["settings", 3]
    preparation = preparation_graph(graph, "w")
    assert context_inputs(preparation, "l", {}, ("clip_index",)) == {"clip_index": 124}
    graph["settings"]["class_type"] = "ArisuMiniMaxH3VideoSettingsUpscale"
    graph["factor"] = {"class_type": "PrimitiveFloat", "inputs": {"value": 2}}
    graph["settings"]["inputs"]["upscale_factor"] = ["factor", 0]
    graph["l"]["inputs"]["clip_index"] = ["settings", 5]
    assert preparation_graph(graph, "w")["l"]["inputs"]["clip_index"] == 2048
    graph["l"]["inputs"]["clip_index"] = ["settings", 4]
    with pytest.raises(ValueError, match="clip_index"):
        preparation_graph(graph, "w")

    def job(identifier: str, length: int = 22) -> Generation:
        directory = owner.temp / identifier
        directory.mkdir(parents=True)
        value = Generation(
            identifier,
            "w",
            "workflow",
            workbench_options({"context_length": length}),
            {},
            directory,
            {"w": {"inputs": {"context_latent": ["l", 0], "vae": ["v", 0]}}, "l": {"class_type": "loader", "inputs": {}}},
        )
        owner.jobs[identifier] = value
        return value

    first = job("first")
    settings = VideoSettings(128, 128, 192, "1:1 (Square)")
    assert node.check_lazy_status(prepare_job="first", context_latent=None) == ["context_latent"]
    node.execute(**inputs(prepare_job="first", context_latent=None, video_settings=settings))
    assert first.prepared.is_set() and not first.motion and vae.calls == 0
    first_clock = job_context(first, [], ResourceBundle())["motion"]
    assert not first_clock["present"] and first_clock["tail_trim_frames"] == 17 and "previous_prompt" not in first_clock
    assert (first_clock["context_length"], first_clock["audio_context_length"]) == (0, 0)
    assert first_clock["delivered_duration_seconds"] == (192 - 17) / 24
    with pytest.raises(ValueError, match="expired"):
        node.execute(**inputs(prepare_job="first"))

    def saved_take(job: Generation, context: Dict[str, Any], **metadata: str):
        path = tmp_path / "clip_00001.safetensors"
        save_file({"video": context["samples"][0].contiguous(), "audio": torch.zeros(1)}, str(path), metadata=metadata)
        job.cpu_context = True
        job.roots = {"input": str(tmp_path)}
        job.motion_source = MediaRef("input", path.name, revision_for(path.stat()))
        job.settings = settings

    monkeypatch.setattr(workbench_execution, "vae_identity", lambda job: job.vae_revision)
    continued = job("continued")
    saved_take(continued, latent, prompt="She reaches for the handle.")
    assert "vae" in node.check_lazy_status(prepare_job="continued", context_latent=latent)
    node.execute(**inputs(prepare_job="continued", context_latent=latent, vae=vae, video_settings=settings))
    assert vae.calls == 1 and len(continued.motion) == 10
    for index, asset in enumerate(continued.motion):
        with Image.open(continued.directory / asset["file"]) as image:
            assert image.getpixel((0, 0)) == (66 + 12 * index,) * 3
        assert asset["sequence_index"] == index and asset["timestamp"] == index / 2
    repeated = job("repeated", 5)
    fresh_vae = Vae()
    # A re-roll with the same visible tail can reuse the stills but has its own saved text.
    saved_take(repeated, latent, prompt="她的手搭上门把。")
    stock = {"samples": NestedTensor((latent["samples"][0], torch.zeros(1)))}
    node.execute(**inputs(prepare_job="repeated", context_latent=stock, vae=fresh_vae))
    assert repeated.motion == continued.motion and fresh_vae.calls == 0 and vae.calls == 1
    clock = job_context(continued, continued.motion, ResourceBundle())["motion"]
    assert clock["previous_prompt"] == "She reaches for the handle."
    assert (clock["hold"], clock["context_length"], clock["audio_context_length"]) == ("masked", 22, 39)
    assert job_context(repeated, repeated.motion, ResourceBundle())["motion"]["previous_prompt"] == "她的手搭上门把。"
    assert clock["delivered_duration_seconds"] == (192 - 22 - 17) / 24 and len(clock["stills"]) == 10
    continued.settings = replace(settings, length=73)
    with pytest.raises(ValueError, match="at least 90 sampled frames"):
        job_context(continued, continued.motion, ResourceBundle())
    # Re-saving the same short latent with a different trim may change the visible stills.
    # The last frame remains at pixel 72; with a 22-frame head the first two stills belong to the previous clip.
    short_latent = source(27)
    for head, expected_first, count in ((0, 0, 7), (22, 24, 5)):
        short = job(f"short-{head}", 22)
        saved_take(short, short_latent, pin_frames=str(head))
        node.execute(**inputs(prepare_job=short.id, context_latent=short_latent, vae=vae))
        assert len(short.motion) == count and short.previous_prompt is None
        with Image.open(short.directory / short.motion[0]["file"]) as image:
            assert image.getpixel((0, 0)) == (expected_first,) * 3
    revised = job("revised-weights")
    revised.vae_revision = "updated-model"
    node.execute(**inputs(prepare_job=revised.id, context_latent=latent, vae=fresh_vae))
    assert fresh_vae.calls == 1
    for steps, window, expected in ((7, 5, [4]), (12, 22, [9, 21]), (37, 56, list(range(10, 107, 12)))):
        selected = job("motion-" + str(steps), window)
        node.execute(**inputs(prepare_job=selected.id, context_latent=source(steps), vae=vae))
        assert len(selected.motion) == len(expected)
        for index, asset in enumerate(selected.motion):
            with Image.open(selected.directory / asset["file"]) as image:
                assert image.getpixel((0, 0)) == (expected[index],) * 3
            assert asset["timestamp"] == index / 2

    def fail_decode(_latent: torch.Tensor):
        raise RuntimeError("incompatible decoder")

    for name, context, decoder in (
        ("phase", source(3), vae),
        ("after trimming", source(2), vae),
        ("masked hold", source(7), vae),
        ("decode", source(17), SimpleNamespace(decode=fail_decode)),
        ("shape", source(17), SimpleNamespace(decode=lambda _latent: torch.zeros(1))),
    ):
        failed = job(name)
        with pytest.raises(ValueError, match=name):
            node.execute(**inputs(prepare_job=name, context_latent=context, vae=decoder))
        assert name in failed.error and failed.preparation_done.is_set() and not failed.motion
        assert not any(failed.directory.iterdir())
    with monkeypatch.context() as local:
        local.setattr(workbench, "CACHE_LIMIT", 1)
        full = job("full-cache")
        with pytest.raises(ValueError, match="capacity"):
            node.execute(**inputs(prepare_job=full.id, context_latent=source(57), vae=vae))
        assert full.error and full.preparation_done.is_set()
    owner.release("workflow")
    assert all(value.cancelled.is_set() for value in owner.jobs.values()) and not owner.cache


def test_workbench_stages_crops_refuses_escapes_and_cancellation_retains_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = tmp_path / "input"
    source.mkdir()
    image_path = source / "reference.png"
    Image.new("RGB", (20, 12), "red").save(image_path)
    original = image_path.read_bytes()
    image = Resource("ref", "image", "input", "reference.png", crop=(2, 2, 8, 6), revision=revision_for(image_path.stat()))
    directory = tmp_path / "stage"
    directory.mkdir()
    payload = {
        "directory": str(directory),
        "roots": {"input": str(source)},
        "frame_count": 22,
        "max_bytes": 100000,
        "resources": [{"role": "reference", "item": image.__dict__}],
    }
    assets = stage(payload)
    with Image.open(directory / assets[0]["file"]) as cropped:
        assert cropped.size == (8, 6) and cropped.getpixel((0, 0)) == (255, 0, 0)
    assert image_path.read_bytes() == original
    # Video sampling ignores soundtrack inclusion; audio is notes only.
    video_path = source / "clip.mkv"
    make_av(video_path)
    sound_path = source / "sound.wav"
    make_audio(sound_path)
    video_original = video_path.read_bytes()
    video = Resource("video", "video", "input", "clip.mkv", clip=(0.5, 1.5), include_audio=False, revision=revision_for(video_path.stat()))
    sound = Resource("sound", "audio", "input", "sound.wav", clip=(0.2, 0.7), revision=revision_for(sound_path.stat()))
    for include in (False, True):
        destination = tmp_path / ("sound-on" if include else "sound-off")
        destination.mkdir()
        prepared = stage(
            {
                **payload,
                "directory": str(destination),
                "max_bytes": 1000000,
                "resources": [
                    {"role": "reference", "item": item.__dict__}
                    for item in (replace(video, include_audio=include), sound, replace(image, muted=True))
                ],
            }
        )
        assert not any(asset.get("resource_id") == "ref" for asset in prepared)
        assert len(prepared) == 8 and all(asset["mime"] == "image/webp" for asset in prepared)
        assert all(asset["resource_id"] == "video" for asset in prepared)
        stills = prepared
        with Image.open(destination / stills[0]["file"]) as still:
            assert still.getpixel((0, 0))[0] == 12
        with Image.open(destination / stills[-1]["file"]) as still:
            assert still.getpixel((0, 0))[0] == 35
        assert stills[0]["timestamp"] == 0 and stills[-1]["timestamp"] < 1.0
        assert [asset["sequence_index"] for asset in stills] == list(range(8))

    # Presentation timestamps, short intervals and exclusive endpoints determine samples.
    variable = source / "variable.mkv"
    make_video(variable, timestamps=[0, 100, 200, 900, 1000, 1100, 1600, 1700, 1900])
    for number, clip in enumerate(((0.1, 1.7), (0.11, 0.19), (0.1, 0.2))):
        destination = tmp_path / ("vfr-" + str(number))
        destination.mkdir()
        selected = replace(video, path=variable.name, clip=clip, revision=revision_for(variable.stat()))
        sampled = stage({**payload, "directory": str(destination), "resources": [{"role": "reference", "item": selected.__dict__}]})
        stamps = [asset["timestamp"] for asset in sampled]
        assert stamps == sorted(set(stamps)) and len(stamps) <= 8
        assert stamps[0] == 0 and stamps[-1] == (1.5 if number == 0 else 0)
        with Image.open(destination / sampled[0]["file"]) as first:
            assert first.getpixel((0, 0))[0] == 1

    # A declared duration can exceed the decoded timeline. More than one missing
    # native tick at EOF still fails even if the header admits the whole clip.
    with monkeypatch.context() as patches:
        duration = media.stream_duration
        patches.setattr(media, "stream_duration", lambda *args, **kwargs: duration(*args, **kwargs) + 0.02)
        destination = tmp_path / "incomplete"
        destination.mkdir()
        selected = replace(video, clip=(0, 2.02))
        with pytest.raises(ValueError, match="incomplete coverage"):
            stage({**payload, "directory": str(destination), "resources": [{"role": "reference", "item": selected.__dict__}]})

    # Cap only oversized pixels, preserve alpha, and retain lossless small pixels.
    for number, size in enumerate(((39, 17), (4000, 20), (5000, 100))):
        alpha = source / ("alpha-" + str(number) + ".png")
        Image.new("RGBA", size, (123, 45, 67, 89)).save(alpha)
        selected = replace(image, path=alpha.name, crop=None, revision=revision_for(alpha.stat()))
        destination = tmp_path / ("alpha-" + str(number))
        destination.mkdir()
        asset = stage({**payload, "directory": str(destination), "resources": [{"role": "reference", "item": selected.__dict__}]})[0]
        with Image.open(destination / asset["file"]) as result:
            assert result.format == "WEBP" and result.size == ((4000, 80) if number == 2 else size)
            if number < 2:
                assert result.getpixel((0, 0)) == (123, 45, 67, 89)
    oriented = source / "oriented.png"
    portrait = Image.new("RGBA", (6, 4), (7, 8, 9, 255))
    exif = portrait.getexif()
    exif[274] = 6
    portrait.save(oriented, exif=exif)
    selected = replace(image, path=oriented.name, crop=(0, 2, 4, 4), revision=revision_for(oriented.stat()))
    destination = tmp_path / "orientation"
    destination.mkdir()
    oriented_asset = stage({**payload, "directory": str(destination), "resources": [{"role": "reference", "item": selected.__dict__}]})[0]
    with Image.open(destination / oriented_asset["file"]) as result:
        assert result.size == (4, 4) and not result.getexif()
    with pytest.raises(ValueError, match="capacity"):
        stage({**payload, "max_bytes": 1})

    # Exercise the encoder's actual bounded sink without allocating noisy megapixel fixtures.
    with monkeypatch.context() as patches:
        for size in (16 * 1024 * 1024 + 1, 32 * 1024 * 1024, 32 * 1024 * 1024 + 1):

            def sized_encode(self: Any, output: Any, size: int = size, **kwargs: Any):
                chunk = b"x" * (1024 * 1024)
                for _ in range(size // len(chunk)):
                    output.write(chunk)
                output.write(chunk[: size % len(chunk)])

            patches.setattr(Image.Image, "save", sized_encode)
            destination = tmp_path / f"image-budget-{size}"
            destination.mkdir()
            bounded = {**payload, "directory": str(destination), "max_bytes": 64 * 1024 * 1024}
            if size <= 32 * 1024 * 1024:
                prepared = stage(bounded)
                assert (destination / prepared[0]["file"]).stat().st_size == size
            else:
                with pytest.raises(ValueError, match="capacity"):
                    stage(bounded)
                assert all(path.stat().st_size <= 32 * 1024 * 1024 for path in destination.iterdir())

    # Notes-only audio never opens a decoder, even for duration probing.
    with monkeypatch.context() as patches:

        def forbidden_decoder(*args: Any, **kwargs: Any):
            raise AssertionError("audio must not open a decoder")

        patches.setattr(media, "open_media", forbidden_decoder)
        assert stage({**payload, "resources": [{"role": "reference", "item": sound.__dict__}]}) == []
    assert video_path.read_bytes() == video_original
    outside = tmp_path / "outside.png"
    outside.write_bytes(original)
    (source / "escape.png").symlink_to(outside)
    for invalid in (replace(image, path="../outside.png"), replace(image, path="escape.png"), replace(image, revision="stale")):
        payload["resources"] = [{"role": "reference", "item": invalid.__dict__}]
        with pytest.raises((ValueError, OSError)):
            stage(payload)
    assert outside.read_bytes() == original
    user = tmp_path / "user"
    custom = user / "skills" / "director"
    custom.mkdir(parents=True)
    (custom / "SKILL.md").write_text("---\nname: director\ndescription: test\n---\nDraft a prompt.")
    assert "custom:director" in skill_catalog(user)
    (custom / "escape").symlink_to(outside)
    assert "custom:director" not in skill_catalog(user)
    (custom / "escape").unlink()

    owner = Workbench(user, tmp_path / "jobs")
    owner.temp.mkdir()
    job = Generation("cancel", "w", "workflow", {}, {}, owner.temp / "cancel", {})
    job.directory.mkdir()
    job.taken = True
    queue_done = threading.Event()
    job.queue_finished = queue_done.is_set
    job.cancelled.set()
    owner.jobs[job.id] = job
    owner.agents.guard.acquire()
    worker = threading.Thread(target=owner.execute, args=(job,))
    worker.start()
    # The request is cancelled but the execution worker still owns its VAE.
    assert not job.preparation_done.wait(0.05) and owner.agents.guard.locked()
    job.preparation_done.set()
    assert owner.agents.guard.locked()
    queue_done.set()
    worker.join(2)
    assert not worker.is_alive() and not owner.agents.guard.locked() and job.state == "cancelled"
    assert not job.directory.exists()
    assert job.public()["generation_elapsed_ms"] is None

    # Complete the real orchestration with a CPU worker, then reuse its staged-media cache.
    marker = poison_parent(tmp_path / "hostile", monkeypatch)
    real_spawn = workbench.subprocess.Popen

    def isolated(arguments: Any, **kwargs: Any) -> Any:
        assert_worker_isolated(arguments, kwargs["env"], real_spawn)
        return real_spawn(arguments, **kwargs)

    monkeypatch.setattr(workbench.subprocess, "Popen", isolated)
    image_info = cli_image(tmp_path, monkeypatch)
    ready = {"docker": True, "agents": {"codex": {**image_info, "ready": True, "selection": {"model": "test", "effort": "medium"}}}}
    monkeypatch.setattr(owner.agents, "status", lambda: ready)
    monkeypatch.setattr(owner.agents, "require_current_image", lambda agent: image_info["image_id"])

    clock = [1000.0]
    monkeypatch.setattr(
        workbench, "time", SimpleNamespace(monotonic=lambda: clock[0], time=workbench.time.time, sleep=workbench.time.sleep)
    )

    monkeypatch.setattr(agent_generation, "time", workbench.time)

    def generated(agent: str, directory: Path, skill: Path, selection: Dict[str, Any], cancelled: threading.Event, deadline: float) -> str:
        assert prepared_job.public()["generation_elapsed_ms"] == 0
        clock[0] += 42.25
        assert prepared_job.public()["generation_elapsed_ms"] == 42250
        clock[0] += 35.75
        if index == 1:
            raise ValueError("provider failed")
        if index == 2:
            cancelled.set()
        if index == 3:
            raise TimeoutError("Docker operation timed out")
        if index == 4:
            # A 59-minute generation succeeds even after 90 seconds of preparation.
            clock[0] += 59 * 60 - 78
            assert clock[0] < deadline <= clock[0] + 60
        context = json.loads((directory / "context.json").read_text())
        assert (
            context["workbench"] == "prompt"
            and "director" not in context
            and context["duration_seconds"] == (124 / 24 if index == 0 else None)
        )
        assert context["version"] == 3 and context["keyframes"] == {"first": None, "last": None}
        assert context["motion"]["present"] is False and context["motion"]["stills"] == []
        assert context["motion"].keys().isdisjoint({"notes", "audio_notes", "audio_continuity", "previous_prompt"})
        assert context["references"][0]["note"] == ("red coat" if index == 0 else "blue coat")
        assert context["assets"][0]["note"] == context["references"][0]["note"]
        assert context["assets"][0]["attachment_index"] == 1
        assert context["references"][0]["inspect"]["type"] == "image"
        assert "selected_crop" not in context["references"][0]
        assert context["assets"][0]["id"] in context["references"][0]["inspect"]["asset_ids"]
        with Image.open(directory / context["assets"][0]["file"]) as prepared:
            assert prepared.size == (8, 6)
        assert (skill / "SKILL.md").read_bytes() == (custom / "SKILL.md").read_bytes()
        return "```markdown\nA red coat in the rain.\n```"

    monkeypatch.setattr(owner.agents, "generate", generated)
    for index, expected_state in enumerate(("complete", "failed", "cancelled", "failed", "complete")):
        options = workbench_options(
            {
                "source_id": "studio",
                "skill": "custom:director",
                "reference_notes": {"studio:ref:input:reference.png": "red coat" if index == 0 else "blue coat"},
            }
        )
        prepared_job = owner.create("w", "active", options, {"w": {"inputs": {}}})
        clock[0] += 90
        assert prepared_job.public()["generation_elapsed_ms"] is None
        prepared_job.resources = ResourceBundle(images=(image,))
        prepared_job.roots = {"input": str(source)}
        if index == 0:
            # Description preparation and the media worker finish while GPU motion is still queued.
            prepared_job.cpu_context = True
            prepared_job.context_graph = {
                "w": {"inputs": {"resources": ["r", 0], "video_settings": ["s", 0]}},
                "r": {
                    "class_type": "ArisuMiniMaxH3ResourceStudio",
                    "inputs": {
                        "aspect_ratio": "16:9 (Widescreen)",
                        "resources_json": json.dumps(
                            {
                                "version": 1,
                                "keyframes": {"first": None, "last": None},
                                "references": [
                                    {
                                        "id": "ref",
                                        "kind": "image",
                                        "root": "input",
                                        "path": "reference.png",
                                        "muted": False,
                                        "crop": {"left": 2, "top": 2, "width": 8, "height": 6},
                                    }
                                ],
                            }
                        ),
                    },
                },
                "s": {
                    "class_type": "ArisuMiniMaxH3VideoSettings",
                    "inputs": {"aspect_ratio": "16:9 (Widescreen)", "megapixels": 1.0, "duration": ["duration", 0]},
                },
                "duration": {"class_type": "PrimitiveFloat", "inputs": {"value": 5.0}},
            }

            def motion_pending(prepared_job: Generation = prepared_job) -> bool:
                if prepared_job.cancelled.is_set():
                    return True
                assert list(prepared_job.directory.glob("*.webp")), "CPU media must finish before waiting for motion"
                assert prepared_job.settings.length == 124
                prepared_job.prepared.set()
                return False

            prepared_job.queue_finished = motion_pending
        else:
            prepared_job.prepared.set()
        owner.execute(prepared_job)
        assert prepared_job.state == expected_state, prepared_job.error
        if expected_state == "complete":
            assert prepared_job.draft == "A red coat in the rain."
        if index == 3:
            assert "timed out" in prepared_job.error.lower() and "60 minutes" in prepared_job.error
        clock[0] += 120
        assert prepared_job.public()["generation_elapsed_ms"] == (59 * 60 * 1000 if index == 4 else 78000)
        assert not prepared_job.directory.exists() and not owner.agents.guard.locked()
        if index == 0:

            def unexpected_worker(*args: Any, **kwargs: Any):
                raise AssertionError("cached references started another conversion worker")

            monkeypatch.setattr(workbench.subprocess, "Popen", unexpected_worker)
    assert len(owner.cache) == 1 and image_path.read_bytes() == original
    assert not marker.exists()

    # A long job's review window starts when the draft is ready.
    clock[0] += 30 * 60 - 120 - 1
    owner.reap()
    assert owner.get(prepared_job.id).public()["draft"] == "A red coat in the rain."
    clock[0] += 2
    owner.reap()
    with pytest.raises(ValueError, match="unavailable"):
        owner.get(prepared_job.id)

    # If final staging exhausts the preparation window or is cancelled, Docker must never start.
    with monkeypatch.context() as handoff:
        handoff.setattr(workbench.subprocess, "Popen", isolated)
        handoff.setattr(owner.agents, "generate", lambda *args: pytest.fail("started Docker after preparation stopped"))
        for cancel in (False, True):
            pending = owner.create("w", "active", {}, {"w": {"inputs": {}}})
            pending.prepared.set()

            def finish_staging(cancel: bool = cancel, pending: Generation = pending):
                if cancel:
                    pending.cancelled.set()
                else:
                    clock[0] += 601

            handoff.setattr(owner, "enforce_budget", finish_staging)
            owner.execute(pending)
            assert pending.state == ("cancelled" if cancel else "failed")
            assert ("cancelled" if cancel else "timed out") in pending.error.lower()
            assert pending.public()["generation_elapsed_ms"] is None and not owner.agents.guard.locked()
    grouped_job = Generation(
        "grouped",
        "w",
        "active",
        workbench_options({"source_id": "studio", "frame_picture_tags": "after_refs"}),
        {},
        owner.temp,
        {},
    )
    grouped_job.settings = VideoSettings(1280, 720, 145, "16:9 (Widescreen)")
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    grouped_job.directory = mixed
    first_image = replace(image, id="first")
    second_video = replace(video, id="second-video")
    mixed_assets = stage(
        {
            **payload,
            "directory": str(mixed),
            "max_bytes": 1000000,
            "resources": [
                {"role": role, "item": item.__dict__}
                for role, item in (("first_keyframe", first_image), ("reference", image), ("reference", video), ("reference", second_video))
            ],
        }
    )
    owner.cache_motion(grouped_job, "mixed-motion", [Image.new("RGB", (16, 16), "blue") for _ in range(4)])
    grouped_job.previous_prompt = "她伸手去开门。\nThe piano continues."
    grouped_job.options["source_id"] = "studio"
    grouped_job.options["reference_notes"] = {
        "studio:ref:input:reference.png": "red coat",
        "studio:video:input:clip.mkv": "slow camera",
        "studio:second-video:input:clip.mkv": "fast camera",
    }
    grouped_resources = ResourceBundle(first=first_image, images=(image,), videos=(video, second_video), audios=(sound,))
    # The Hybrid consuming the prompt may have different settings from the Workbench's inputs.
    grouped_job.settings = replace(grouped_job.settings, frame_picture_tags="before_refs")
    grouped = job_context(grouped_job, mixed_assets + grouped_job.motion, grouped_resources)
    assert grouped["frame_picture_tags"] == "after_refs"
    assert grouped["keyframes"]["first"]["asset_id"] == mixed_assets[0]["id"] and grouped["keyframes"]["last"] is None
    assert grouped["motion"]["present"] and len(grouped["motion"]["stills"]) == 4
    assert grouped["duration_seconds"] == 145 / 24
    assert grouped["motion"]["delivered_duration_seconds"] == (145 - 22 - 17) / 24
    # A direct delivery remaps the two video timelines without changing the CLI manifest.
    limits = {"max_images": 10, "context_tokens": 64000, "image_types": ["image/webp"], "max_request_bytes": 1048576}
    grouped_job.selection = image_info
    guide = mixed / "skill"
    guide.mkdir()
    # A shared writer illustrates Director mount paths and uses short names for local references.
    definition = guide / "SKILL.md"
    definition.write_text(
        "For example, from `writing/12/SKILL.md` read `writing/12/references/example.txt`.\n"
        "Read [rules.md](nested/rules.md). See `cast.md`.\n"
        "Source [voice.txt](https://example.org/voice.txt).",
        encoding="utf-8",
    )
    (guide / "nested").mkdir()
    (guide / "nested" / "rules.md").write_text("Use short sentences. See [dialogue](references/voice.txt#style).", encoding="utf-8")
    references = guide / "references"
    references.mkdir()
    (references / "cast.md").write_text("Read `voice.txt` for dialogue.", encoding="utf-8")
    (references / "voice.txt").write_text("Speak softly.", encoding="utf-8")
    (references / "example.txt").write_text("Unrelated example.", encoding="utf-8")
    (guide / "rules.md").write_text("Unrelated label.", encoding="utf-8")
    (guide / "voice.txt").write_text("Shadowed by the sibling.", encoding="utf-8")
    (guide / "private.md").write_text("Do not disclose this.", encoding="utf-8")
    grouped_job.options["skill"] = "custom:chosen"
    (mixed / "context.json").write_text(compile_request(grouped_job, "prompt", grouped, None).request.text)
    monkeypatch.syspath_prepend(str(workbench.ASSETS))
    validated = importlib.import_module("contract").context(mixed)
    assert validated["workbench"] == "prompt" and validated["motion"]["previous_prompt"] == grouped_job.previous_prompt
    assert validated["motion"].keys().isdisjoint({"notes", "audio_notes", "audio_continuity"})
    assert len(validated["assets"]) == 22 and len({a["id"] for a in validated["assets"]}) == 22
    assert all("selected_clip" not in ref for ref in validated["references"])
    for asset in validated["assets"]:
        assert "source_timestamp" not in asset
        assert asset["file"] == asset["id"] + ".webp"
        assert (
            asset["note"]
            == {"first": "", "ref": "red coat", "video": "slow camera", "second-video": "fast camera", "motion": ""}[asset["resource_id"]]
        )
    grouped_job.options["agent"] = "native"
    grouped_job.selection = {"capabilities": limits, "generation": {"output_tokens": 2048}}
    delivery = compile_request(grouped_job, "prompt", grouped, None)
    assert set(delivery.documents) == {
        "custom:chosen / SKILL.md",
        "custom:chosen / nested/rules.md",
        "custom:chosen / references/cast.md",
        "custom:chosen / references/voice.txt",
    }
    assert "Speak softly." in delivery.request.text and "private.md" not in delivery.request.text
    assert delivery.previous and delivery.notes and len(grouped["assets"]) == 22
    submitted = json.loads(delivery.request.text)["context"]
    assert submitted["hybrid_tags"]["<Picture 1>"] == "ref" and submitted["hybrid_tags"]["<Picture 2>"] == "first"
    assert submitted["hybrid_tags"]["<Video 2>"] == "second-video" and "<Video 3>" not in submitted["hybrid_tags"]
    assert [a["attachment_index"] for a in submitted["assets"]] == list(range(1, 11))
    assert [a["id"] for a in submitted["assets"]] == [path.stem for path in delivery.request.images]
    for reference in submitted["references"][1:3]:
        frames = reference["inspect"]["frames"]
        sent = [row for row in submitted["assets"] if row["resource_id"] == reference["id"]]
        assert [frame["asset_id"] for frame in frames] == [row["id"] for row in sent]
        assert all(row["note"] == reference["note"] for row in sent)
        prepared = [row for row in grouped["assets"] if row["resource_id"] == reference["id"]]
        assert sent[0]["id"] == prepared[0]["id"] and sent[-1]["id"] == prepared[-1]["id"]
    assert submitted["motion"]["stills"][-1] == grouped["motion"]["stills"][-1]
    with monkeypatch.context() as isolated:
        _check_instructions(grouped_job, grouped, isolated)
    # Both locks and all independent images survive the 15 to 10 reduction.
    grouped_job.motion = []
    owner.cache_motion(grouped_job, "full-motion", [Image.new("RGB", (16, 16), (n, 0, 0)) for n in range(10)])
    bundle = ResourceBundle(
        first=first_image, last=replace(image, id="last"), images=(image, replace(image, id="b"), replace(image, id="c"))
    )
    locks = stage(
        {
            **payload,
            "directory": str(mixed),
            "max_bytes": 1000000,
            "resources": [
                {"role": role, "item": item.__dict__}
                for role, item in zip(
                    ("first_keyframe", "last_keyframe", "reference", "reference", "reference"), bundle.sources(), strict=True
                )
            ],
        }
    )
    full = job_context(grouped_job, locks + grouped_job.motion, bundle)
    proposal = compile_request(grouped_job, "prompt", full, None)
    assert [item["id"] for item in proposal.images[:5]] == [a["id"] for a in locks]
    assert len(proposal.images) == 10 and proposal.images[-1]["id"] == grouped_job.motion[-1]["id"]
    limits["max_images"] = 5
    with pytest.raises(ValueError, match="6 images"):
        compile_request(grouped_job, "prompt", full, None)
    limits.update(max_images=10, context_tokens=2050)
    with pytest.raises(ValueError, match="window"):
        compile_request(grouped_job, "prompt", full, None)
    limits["context_tokens"] = 64000
    (guide / "nested" / "rules.md").unlink()
    with pytest.raises(ValueError, match=r"nested/rules\.md"):
        compile_request(grouped_job, "prompt", full, None)
    for unsafe in ("../private.md", "writing/1/../private.md", "/private.md"):
        definition.write_text(f"Read `{unsafe}`.", encoding="utf-8")
        with pytest.raises(ValueError, match="inside the selected guide"):
            compile_request(grouped_job, "prompt", full, None)
    (references / "alias.md").symlink_to(guide / "private.md")
    definition.write_text("See `alias.md`.", encoding="utf-8")
    with pytest.raises(ValueError, match="document"):
        compile_request(grouped_job, "prompt", full, None)
    owner.release("active")
    assert not owner.cache
    with pytest.raises(ValueError, match="closed"):
        owner.create("w", "active", {}, {"w": {"inputs": {}}})
    assert not owner.agents.guard.locked()

    # A staged film reuses these media, with a different order and role for the still.
    _direct_film(tmp_path, user, payload)


def _check_instructions(job: Generation, context: Dict[str, Any], patch: pytest.MonkeyPatch):
    """Compare bytes delivered before and after a change to one packaged source."""
    prompts = importlib.import_module("prompts")
    base = job.directory / "pack"
    parts = shutil.copytree(workbench.ASSETS / "instructions", base / "instructions")
    patch.setattr(agent_instructions, "ASSETS", base)
    guide = job.directory / "skill"
    key = job.options["skill"]
    director = SimpleNamespace(writer_folders={key: guide})
    direction = {"mode": "prompts", "segments": [{"skill": key}], "targets": ["a"]}
    direct = {
        **job.selection,
        "model": "local",
        "generation": {"output_tokens": 2048, "structured_output": "fenced_json", "max_tokens_field": "max_tokens"},
    }

    def capture(name: str) -> Dict[Tuple[str, str], bytes]:
        patch.setattr(prompts, "COMPILED", base / name)
        prompts.build(parts, prompts.COMPILED)
        cli = {"instructions": prompts.metadata()}
        requests = {}
        for phase in ("prompt", "plan", "refine", "revise", "review", "write"):
            scope = {**direction, "task": phase}
            data = context if phase == "prompt" else {**context, "workbench": "director", "director": scope}
            schema = None if phase in ("prompt", "write") else director_generation.response_schema(phase, "fenced_json", scope)
            for agent in ("codex", "grok", "api", "native"):
                profile = cli if agent in ("codex", "grok") else direct
                selected = replace(job, options={**job.options, "agent": agent}, selection=profile, director=director)
                delivery = compile_request(selected, phase, data, schema)
                request = delivery.request
                if profile is cli:
                    assert not request.system
                    body = prompts.compiled_path(phase).read_bytes()
                elif agent == "api":
                    body = json.loads(agent_api.payload(profile, request))["messages"][0]["content"].encode()
                else:
                    body = request.system.encode()
                assert delivery.system_digest == hashlib.sha256(body).hexdigest(), (agent, phase)
                requests[agent, phase] = body
            assert requests["codex", phase] == requests["grok", phase]
            assert requests["api", phase] == requests["native", phase]
        return requests

    original = capture("baseline")
    # A CLI schema is counted once in the manifest. The system prompt consumes
    # context space but none of the 1 MiB mounted metadata allowance.
    grok = replace(job, options={**job.options, "agent": "grok"}, selection={"instructions": prompts.metadata()})
    scope = {**direction, "task": "review"}
    data = {**context, "workbench": "director", "director": scope}
    schema = director_generation.response_schema("review", "fenced_json", scope)
    request = compile_request(grok, "review", data, schema).request
    manifest = json.loads(request.text)
    assert manifest["director"]["schema"] == schema
    size = (
        len(original["grok", "review"])
        + len(request.text.encode())
        + sum((guide / name).stat().st_size for name in manifest["guide_documents"])
    )
    grok.selection["context_window"] = token_estimate(size, len(request.images), 64000, 0)
    compile_request(grok, "review", data, schema)
    grok.selection["context_window"] -= 1
    with pytest.raises(InputBudgetExceeded):
        compile_request(grok, "review", data, schema)
    del grok.selection["context_window"]
    data["requirements"] += "x" * (1024 * 1024 - len(request.text.encode()))
    compile_request(grok, "review", data, schema)
    data["requirements"] += "x"
    with pytest.raises(InputBudgetExceeded):
        compile_request(grok, "review", data, schema)

    for part in ("review", "direct", "cli", "common"):
        path = parts / (part + ".txt")
        saved = path.read_bytes()
        path.write_bytes(saved + "临时规则".encode())
        updated = capture(part)
        for (agent, phase), body in original.items():
            protocol = "cli" if agent in ("codex", "grok") else "direct"
            assert (updated[agent, phase] != body) == (part in ("common", phase, protocol)), (part, agent, phase)
        path.write_bytes(saved)

    def check_guides(selected: Generation, phase: str, data: Dict[str, Any], *references: str):
        """Compare the CLI reading list with the documents delivered inline for this assignment."""
        schema = None if phase in ("prompt", "write") else director_generation.response_schema(phase, "fenced_json", data["director"])
        cli = replace(selected, options={**selected.options, "agent": "grok"}, selection=grok.selection)
        mounted = compile_request(cli, phase, data, schema)
        inline = compile_request(selected, phase, data, schema)
        names = json.loads(mounted.request.text)["guide_documents"]
        assert names == ["SKILL.md", *(f"references/{name}" for name in references)], phase
        assert mounted.mount is not None
        assert mounted.documents == inline.documents
        expected = [(mounted.mount / name).read_text(encoding="utf-8") for name in names]
        assert [doc["text"] for doc in json.loads(inline.request.text)["guides"]] == expected
        api = replace(selected, options={**selected.options, "agent": "api"}, selection=direct)
        remote = compile_request(api, phase, data, schema)
        content = json.loads(agent_api.payload(direct, remote.request))["messages"][1]["content"]
        assert [doc["text"] for doc in json.loads(content[0]["text"])["guides"]] == expected

    # A change in the guide or in motion evidence must never select another task.
    writers = {}
    manuals = {"bundled:no-ref": ("base-en.txt",), "bundled:with-ref": ("base-en.txt", "ref-en.txt")}
    for name in ("custom:chosen", *manuals):
        directory = job.directory
        if name.startswith("bundled:"):
            directory = base / name.removeprefix("bundled:")
            writers[name] = shutil.copytree(workbench.ASSETS / "skills" / "writing" / directory.name, directory / "skill")
            for image in job.directory.glob("*.webp"):
                shutil.copyfile(image, directory / image.name)
        writer = replace(job, directory=directory, options={**job.options, "skill": name})
        for data in (context, job_context(replace(writer, motion=[]), [], ResourceBundle())):
            delivery = compile_request(writer, "prompt", data, None)
            assert delivery.request.system.encode() == original["native", "prompt"]
            assert any(doc.endswith("motion-context.md") for doc in delivery.documents) == (
                name.startswith("bundled:") and data["motion"]["present"]
            )
        if name in writers:
            check_guides(writer, "prompt", context, *manuals[name], "practical-tips.md", "prompt.md", "motion-context.md")

    directory = base / "sequence-director"
    shutil.copytree(workbench.ASSETS / "skills" / "director" / directory.name, directory / "skill")
    film = replace(
        job,
        directory=directory,
        options={**job.options, "skill": "bundled:sequence-director"},
        director=SimpleNamespace(writer_folders=writers),
    )
    empty = job_context(replace(job, motion=[]), [], ResourceBundle())
    planning = {**empty, "workbench": "director", "director": {**direction, "task": "plan"}}
    checking = {**planning, "director": {**direction, "task": "review"}}
    # The same custom guide can keep a complete index without selecting its links or their dependencies.
    rules = guide / "workbench.json"
    manifest = {
        "version": 1,
        "common": ["references/cast.md"],
        "tasks": {"prompt": ["references/cast.md", "references/example.txt"], "review": ["references/missing.md"]},
        "conditions": {"motion_context": ["references/tail.md"], "revision": ["references/voice.txt"]},
    }
    (guide / "references" / "tail.md").write_text("Continue the motion.")
    rules.write_text(json.dumps(manifest))
    check_guides(job, "prompt", empty, "cast.md", "example.txt")
    check_guides(job, "prompt", context, "cast.md", "example.txt", "tail.md")
    check_guides(job, "plan", planning, "cast.md")
    with pytest.raises(ValueError, match="guide document"):
        check_guides(job, "review", checking)
    revised = {**planning, "director": {**direction, "task": "write", "original_prompt": ""}}
    check_guides(replace(job, director=director), "write", revised, "cast.md", "voice.txt")
    for invalid in (
        '{"version":1,',
        '{"version":1,"version":1}',
        '{"version":true}',
        '{"version":2}',
        '{"version":1,"task":{}}',
        '{"version":1,"tasks":{"unknown":[]}}',
        '{"version":1,"conditions":{"unknown":[]}}',
        '{"version":1,"common":"cast.md"}',
        '{"version":1,"common":[null]}',
        '{"version":1,"common":["director.json"]}',
        '{"version":1,"common":[" private.md"]}',
        '{"version":1,"common":["private.md/."]}',
        '{"version":1,"common":["%2e%2e/private.md"]}',
        '{"version":1,"tasks":{"review":["../private.md"]}}',
    ):
        rules.write_text(invalid)
        with pytest.raises(ValueError, match=r"workbench\.json"):
            compile_request(job, "prompt", empty, None)
    rules.unlink()
    check_guides(film, "review", checking, "review.md", "suggestions.md")
    review_guide = directory / "skill" / "references" / "review.md"
    review_guide.unlink()
    with pytest.raises(ValueError, match="guide document"):
        check_guides(film, "review", checking, "review.md", "suggestions.md")
    review_guide.symlink_to("plan.md")
    with pytest.raises(ValueError, match="guide document"):
        check_guides(film, "review", checking, "review.md", "suggestions.md")
    check_guides(film, "plan", planning, "design.md", "plan.md")
    check_guides(film, "refine", {**planning, "director": {**direction, "task": "refine"}}, "design.md", "refine.md", "suggestions.md")
    check_guides(film, "revise", {**planning, "director": {**direction, "task": "revise"}}, "revise.md", "suggestions.md")

    for name, folder in writers.items():
        scope = {"task": "write", "segments": [{"skill": name}]}
        clip = {**empty, "workbench": "director", "director": scope}
        required = (*manuals[name], "practical-tips.md", "director.md")
        check_guides(film, "write", clip, *required)
        # A planned continuation can lack stills. A blank original still needs revision instructions.
        clip["motion"] = {**empty["motion"], "context_length": 22}
        check_guides(film, "write", clip, *required, "motion-context.md")
        scope["original_prompt"] = ""
        check_guides(film, "write", clip, *required, "revision.md", "motion-context.md")
        scope.update(original_prompt="The train arrives.", revision_plan={})
        check_guides(film, "write", {**clip, "motion": empty["motion"]}, *required, "revision.md")

        (folder / "references" / manuals[name][-1]).unlink()
        with pytest.raises(ValueError, match="guide document"):
            compile_request(film, "write", clip, None)

    review = {**context, "workbench": "director", "director": {**direction, "task": "review"}}
    for phase, data, invalid_schema in (
        ("../review", context, None),
        ("prompt", context, {}),
        ("prompt", {**context, "director": direction}, None),
        ("write", context, None),
        ("review", {**context, "workbench": "director", "director": {**direction, "task": "plan"}}, None),
        ("review", review, None),
        ("review", review, director_generation.response_schema("plan", "fenced_json", direction)),
        ("write", {**review, "director": {**direction, "task": "write"}}, schema),
    ):
        with pytest.raises(ValueError):
            compile_request(job, phase, data, invalid_schema)
    path = parts / "prompt.txt"
    for invalid in (b" \n", b"\xff", b"x" * 65537):
        path.write_bytes(invalid)
        with pytest.raises(ValueError):
            compile_request(job, "prompt", context, None)
    path.unlink()
    with pytest.raises(ValueError):
        compile_request(job, "prompt", context, None)
    path.symlink_to(guide / "SKILL.md")
    with pytest.raises(ValueError):
        compile_request(job, "prompt", context, None)


def _direct_film(tmp_path: Path, user: Path, payload: Dict[str, Any]):
    skills = skill_catalog(user)
    first = {
        "id": "arrival",
        "seconds": 10,
        "transition": "cut",
        "overlap_frames": 0,
        "opening": "The door opens",
        "closing": "By the clock",
        "intent": "Enter the station",
        "skill": "bundled:with-ref",
        "skill_reason": "Several references",
        "bindings": [{"asset_id": "pan", "role": "video"}, {"asset_id": "coat", "role": "first"}, {"asset_id": "bell", "role": "audio"}],
    }
    last = {
        **first,
        "id": "wave",
        "transition": "continuation",
        "overlap_frames": 22,
        "opening": "Look up",
        "closing": "An empty platform",
        "intent": "Wave goodbye",
        "skill": "bundled:no-ref",
        "skill_reason": "Locked",
        "bindings": [],
    }
    original = {
        "version": 1,
        "film": {"brief": "Say goodbye", "min_seconds": 0.5},
        "selected": "arrival",
        "assets": [
            {"id": "coat", "root": "input", "kind": "image", "path": "reference.png", "note": "Red"},
            {"id": "pan", "root": "input", "kind": "video", "path": "clip.mkv", "clip": {"start": 0.5, "end": 1.5}, "include_audio": False},
            {"id": "bell", "root": "input", "kind": "audio", "path": "sound.wav", "clip": {"start": 0.2, "end": 0.7}},
        ],
        "segments": [{**first, "prompt": "Go inside.", "skill_locked": False}, {**last, "prompt": "Turn.", "skill_locked": True}],
    }

    def prepare(task: str, mode: str) -> Generation:
        graph = {"d": {"class_type": "ArisuMiniMaxH3DirectorWorkbench", "inputs": {"film_json": json.dumps(original)}}}
        action = {"task": task, "request": "Slower" if task == "refine" else ""}
        director = DirectorTask.capture(action, graph, "d", skills)
        directory = tmp_path / task
        directory.mkdir()
        job = Generation(
            task, "d", "tab", workbench_options({}), {"generation": {"structured_output": mode}}, directory, {}, director=director
        )
        job.options["agent"] = "api"
        job.roots = payload["roots"]
        job.resources = director.prepare_resources(job.roots)
        return job

    job = prepare("plan", "json_schema")
    assets = stage(
        {
            **payload,
            "directory": str(job.directory),
            "max_bytes": 1000000,
            "resources": [{"role": "reference", "item": item.__dict__} for item in job.resources.sources()],
        }
    )
    context = job_context(job, assets, job.resources)
    context["director"] = job.director.stage(job.directory / "skill", skills, 1024 * 1024, skill_catalog(user, directors=True))
    coverage = [{"requirement": "Goodbye", "segment_ids": ["wave"]}]
    outline = {"version": 1, "outline": "A farewell", "continuity": "Noon", "coverage": coverage, "segments": [first, last]}
    previews = []

    def invoke(phase: str, data: Dict[str, Any], validate: Callable[[str, List[Dict[str, Any]]], Any], **progress: Any) -> Any:
        images = retained(data["assets"], 3)

        def accept(text: str) -> Any:
            return validate(text, images)

        if phase == "plan":
            # The same video has both delivered and omitted stills. Only a delivered ID can stand for it.
            omitted = next(a["id"] for a in data["assets"] if a not in images)
            for change in (
                {"coverage": coverage * 2},
                {"coverage": [{"requirement": "Goodbye", "segment_ids": ["unknown"]}]},
                {"segments": [first, first, last]},
                {"segments": [first]},
                {"segments": [{**first, "prompt": "Premature"}, last]},
                {"segments": [{**first, "skill": "bundled:no-ref"}, last]},
                {"segments": [first, {**last, "skill": "bundled:with-ref"}]},
                {"segments": [first, {**last, "overlap_frames": 56, "seconds": 5}]},
                {"segments": [{**first, "bindings": [{"role": "video", "asset_id": omitted}]}, last]},
            ):
                with pytest.raises(ValueError):
                    accept(json.dumps({**outline, **change}))
            still = next(a["id"] for a in images if a["resource_id"] == "pan")
            bindings = [{"role": "video", "asset_id": still}, *first["bindings"][1:]]
            return accept(json.dumps({**outline, "segments": [{**first, "bindings": bindings}, last]}))
        direction = data["director"]
        assert len(previews) == 2 and previews[1]["director"]["previous"]["prompt"] is None
        assert [row["id"] for row in direction["writing_skills"]] == [direction["segments"][0]["skill"]]
        if progress["segment_index"] == 1:
            assert data["frame_count"] == 243 and direction["next_opening"] == last["opening"]
            assert [a["resource_id"] for a in data["assets"]] == ["pan"] * 8 + ["coat"]
            assert data["assets"][-1]["note"] == "Red" and data["assets"][-1]["role"] == "first_keyframe"
            assert data["keyframes"]["first"]["asset_id"] == data["assets"][-1]["id"]
            for invalid in (
                h3_prompt("<Audio:pan>"),
                h3_prompt("<Picture:secret>"),
                h3_prompt(f"<Video:{data['assets'][1]['id']}>"),
                "<think>secret</think>",
                "<tool_call/>",
                "x" * 7001,
                "summary: Incomplete",
                h3_prompt("Wrong writer", references=False),
            ):
                with pytest.raises(ValueError) as error:
                    accept("```markdown\n" + invalid + "\n```")
                assert "secret" not in str(error.value)
            return accept("```markdown\n" + h3_prompt("<Picture 1> hears <Audio 1>.") + "\n```")
        assert data["motion"]["audio_context_length"] == 39 and data["motion"]["delivered_duration_seconds"] == 204 / 24
        assert direction["previous"]["prompt"] == h3_prompt("<Picture:coat> hears <Audio:bell>.")
        assert not data["assets"] and not data["references"] and not direction["library"]
        return accept("```text\n" + h3_prompt("Wave slowly.", references=False) + "\n```")

    draft = json.loads(director_generation.generate(job, context, invoke, prepare_writers=previews.extend))
    assert draft["segments"][0]["bindings"] == first["bindings"]
    assert draft["coverage"] == {"Goodbye": ["wave"]} and draft["segments"][1]["skill_locked"]
    assert (
        draft["segments"][1]["prompt"] == h3_prompt("Wave slowly.", references=False)
        and job.director.document["segments"][1]["prompt"] == "Turn."
    )

    # A replacement must still supply enough frames to its unchanged successor.
    job = prepare("refine", "json_object")
    context = job_context(job, assets, job.resources)
    context["director"] = job.director.stage(job.directory / "skill", skills, 1024 * 1024, skill_catalog(user, directors=True))

    def revise(phase: str, data: Dict[str, Any], accept: Callable[[str, List[Dict[str, Any]]], Any], **progress: Any) -> Any:
        if phase == "write":
            assert data["director"]["original_prompt"] == "Go inside." and data["director"]["next_opening"] == "Look up"
            with pytest.raises(ValueError):
                accept("```text\n" + h3_prompt("<Picture 2>") + "\n```", data["assets"])
            return accept("```text\n" + h3_prompt("Walk through the doorway.") + "\n```", data["assets"])
        result = {"version": 1, "suggestions": ["Extend the wave."]}
        segment = first
        for invalid in ({"seconds": 0.8}, {"id": "wave"}, {"uid": "forged"}, {"prompt": "<Picture 2>"}):
            with pytest.raises(ValueError):
                accept(json.dumps({**result, "segment": {**segment, **invalid}}), data["assets"])
        return accept(json.dumps({**result, "segment": segment}), data["assets"])

    revision = json.loads(director_generation.generate(job, context, revise))
    assert revision["segment"]["id"] == "arrival" and revision["suggestions"] == ["Extend the wave."]
    assert job.director.document["segments"] == original["segments"]

    # Two disjoint revisions use different selections of the same source. Neither may replace the intervening cut.
    crop = {"left": 2, "top": 1, "width": 6, "height": 5}
    fixed = {**original["segments"][1], "transition": "cut", "overlap_frames": 0}
    end = {
        **original["segments"][0],
        "id": "return",
        "prompt": "Look back.",
        "bindings": [{"asset_id": "coat", "role": "image", "crop": crop}],
    }
    film = {**original, "selected": "wave", "segments": [original["segments"][0], fixed, end]}
    make_video(Path(payload["roots"]["input"]) / "silent.mkv", seconds=2)
    film["assets"] = [dict(a, path="silent.mkv", include_audio=True) if a["id"] == "pan" else a for a in original["assets"]]
    graph = {"d": {"class_type": "ArisuMiniMaxH3DirectorWorkbench", "inputs": {"film_json": json.dumps(film)}}}
    suggestions = [
        {
            "segment_id": "return",
            "category": "wardrobe",
            "priority": "required",
            "reason": "Match arrival.",
            "instruction": "Use blue.",
            "preserve": ["Watch"],
        }
    ]
    action = {
        "task": "revise",
        "request": "Blue coat",
        "targets": ["return", "arrival"],
        "mode": "direction",
        "check": True,
        "suggestions": suggestions,
    }
    for override in (
        {"targets": []},
        {"targets": ["return", "return"]},
        {"targets": ["missing"]},
        {"targets": ["arrival"]},
        {"predecessors": {"wave": {}}},
    ):
        with pytest.raises(ValueError):
            DirectorTask.capture({**action, **override}, graph, "d", skills)
    task = DirectorTask.capture(action, graph, "d", skills)
    job.director = task
    job.resources = task.prepare_resources(job.roots)
    job.directory = tmp_path / "batch"
    job.directory.mkdir()
    assets = stage(
        {
            **payload,
            "directory": str(job.directory),
            "max_bytes": 1000000,
            "resources": [{"role": "reference", "item": item.__dict__} for item in job.resources.sources()],
        }
    )
    context = job_context(job, assets, job.resources)
    context["director"] = task.stage(job.directory / "skill", skills, 1024 * 1024, skill_catalog(user, directors=True))
    targets = ["arrival", "return"]
    entries = [{"id": key, "instruction": "Blue", "intent": "Cross", "opening": "Hold", "closing": "Turn"} for key in targets]
    plan = {
        "version": 1,
        "segments": entries,
        "global_rules": "Blue coat",
        "continuity": "Noon",
        "boundaries": "Match the cut",
        "preserve": "Watch",
        "coverage": [{"requirement": "Blue", "segment_ids": targets}],
        "conflicts": [],
        "suggestions": [],
    }

    def batch(phase: str, data: Dict[str, Any], accept: Callable[..., Any], **progress: Any) -> Any:
        info = data["director"]
        if phase == "revise":
            assert info["targets"] == targets and info["segments"][1]["prompt"] == "Turn."
            for invalid in (
                {"segments": entries[:1]},
                {"segments": [entries[0], entries[0]]},
                {"segments": [entries[0], {**entries[1], "seconds": 5}]},
                {"film_changes": {}},
                {"suggestions": suggestions},
                {"coverage": coverage},
                {"coverage": [{"requirement": "Blue", "segment_ids": ["arrival"]}]},
            ):
                with pytest.raises(ValueError):
                    accept(json.dumps({**plan, **invalid}), [])
            return accept(json.dumps(plan), [])
        if phase == "write":
            if info["selected"] == "return":
                assert info["original_prompt"] == "Look back." and info["previous"]["prompt"] == "Turn."
                assert info["suggestions"] == suggestions
                assert [(a["resource_id"], a["width"], a["height"]) for a in data["assets"]] == [("coat", 6, 5)]
            else:
                assert info["next_opening"] == "Look up" and data["assets"][-1]["width"] != 6
                assert not info["suggestions"]
                with pytest.raises(ValueError):
                    accept("```text\n" + h3_prompt("<Audio:pan>") + "\n```", data["assets"])
                return accept("```text\n" + h3_prompt("Blue <Picture 1>. <Audio 1>") + "\n```", data["assets"])
            assert info["revision_plan"]["global_rules"] == "Blue coat" and info["request"] == "Blue coat"
            return accept("```text\n" + h3_prompt("Blue <Picture 1>.") + "\n```", data["assets"])
        assert phase == "review"
        assert info["suggestion_targets"] == ["wave"]
        if split and not info["grouped"]:
            # The full request fits exactly until the context window loses one token.
            full = compile_request(job, phase, data, progress["schema"])
            size = len(full.request.text.encode()) + len(full.request.system.encode())
            limits["context_tokens"] = token_estimate(size, len(full.images), 64000, 2048) + 2048
            compile_request(job, phase, data, progress["schema"])
            limits["context_tokens"] -= 1
        compile_request(job, phase, data, progress["schema"])
        if info["grouped"]:
            [current] = info["targets"]
            other = next(key for key in targets if key != current)
            check = {**info["revision_plan"]["coverage"][0], "status": "warning", "detail": f"Check the join with {other}."}
            response = {"version": 1, "checks": [check], "corrections": [], "suggestions": []}
            for field in ("corrections", "suggestions"):
                with pytest.raises(ValueError):
                    accept(json.dumps({**response, field: [{**suggestions[0], "segment_id": other}]}), [])
            response["suggestions"] = [{**suggestions[0], "segment_id": info["suggestion_targets"][0]}]
            return accept(json.dumps(response), [])
        assert [s["prompt"] for s in info["segments"]] == [
            h3_prompt("Blue <Picture:coat>. <Audio:bell>"),
            "Turn.",
            h3_prompt("Blue <Picture:coat>."),
        ]
        check = {"requirement": "Blue", "segment_ids": targets, "detail": "Both coats match.", "status": "pass"}
        response = {"version": 1, "checks": [check], "corrections": [], "suggestions": []}
        for invalid in ({"checks": [{**check, "segment_ids": ["arrival"]}]}, {"corrections": [{**suggestions[0], "segment_id": "wave"}]}):
            with pytest.raises(ValueError):
                accept(json.dumps({**response, **invalid}), [])
        return accept(json.dumps(response), [])

    job.options["skill"] = "bundled:sequence-director"
    job.selection["generation"]["output_tokens"] = 2048
    limits = {"max_images": 64, "context_tokens": 64000, "image_types": ["image/webp"], "max_request_bytes": 1048576}
    job.selection["capabilities"] = limits
    for split in (False, True):
        revised = json.loads(director_generation.generate(job, context, batch))
        assert [s["id"] for s in revised["changes"]] == targets and revised["review"]["checks"]
        assert task.document["segments"] == film["segments"] and revised["changes"][1]["bindings"] == end["bindings"]
        if split:
            assert [s["segment_id"] for s in revised["suggestions"]] == ["wave"]

    # Revise the entire sequence. Split an oversized review without dropping either side of the join.
    graph["d"]["inputs"]["film_json"] = json.dumps(original)
    complete = {**action, "targets": ["arrival", "wave"], "suggestions": []}
    with pytest.raises(ValueError):
        DirectorTask.capture(
            {**complete, "predecessors": {"wave": {"segment": "arrival", "project": "", "take": "a" * 32, "video": "clip.mp4"}}},
            graph,
            "d",
            skills,
        )
    task = DirectorTask.capture(complete, graph, "d", skills)
    job.director = task
    job.resources = task.prepare_resources(job.roots)
    context = job_context(job, [a for a in assets if a["resource_id"] in task.originals], job.resources)
    job.directory = tmp_path / "entire"
    job.directory.mkdir()
    context["director"] = task.stage(job.directory / "skill", skills, 1024 * 1024, skill_catalog(user, directors=True))

    def entire(phase: str, data: Dict[str, Any], accept: Callable[..., Any], **progress: Any) -> Any:
        info = data["director"]
        if phase == "revise":
            changes = {"outline": "Leave", "continuity": "Blue", "coverage": coverage}
            result = {
                **plan,
                "film_changes": changes,
                "segments": [entries[0], {**entries[1], "id": "wave"}],
                "coverage": [{"requirement": "Blue", "segment_ids": complete["targets"]}],
            }
            return accept(json.dumps(result), [])
        if phase == "write":
            if info["selected"] == "wave":
                assert info["previous"]["prompt"] == h3_prompt("Blue.") and not data["motion"]["present"]
            return accept("```text\n" + h3_prompt("Blue.", references=info["selected"] == "arrival") + "\n```", data["assets"])
        assert info["suggestion_targets"] == []
        if not info["grouped"]:
            raise InputBudgetExceeded("Comparison too large")
        assert all(s["prompt"] for s in info["segments"])
        assert len(info["original_prompts"]) == 1 and info["revision_plan"]["global_rules"] == "Blue coat"
        check = {**info["revision_plan"]["coverage"][0], "status": "pass", "detail": "Matches"}
        return accept(json.dumps({"version": 1, "checks": [check], "corrections": [], "suggestions": []}), [])

    result = json.loads(director_generation.generate(job, context, entire))
    assert [c["segment_ids"] for c in result["review"]["checks"]] == [["arrival"], ["wave"]]
    assert result["film_changes"]["coverage"] == {"Goodbye": ["wave"]} and result["changes"][1]["skill_locked"]
