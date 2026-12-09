"""Actual executor cache retention across bounded motion preparation jobs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import comfy.model_management
import execution
import nodes
import pytest

from src.arisu_nodes.minimax_h3 import workbench_execution
from src.arisu_nodes.minimax_h3.workbench import Generation

pytestmark = pytest.mark.comfyui


def test_motion_preparation_preserves_video_cache_on_success_failure_and_interrupt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls = []

    class Output:
        @classmethod
        def INPUT_TYPES(cls):
            return {"required": {"value": ("INT",)}}

        RETURN_TYPES = ("INT",)
        FUNCTION = "run"
        OUTPUT_NODE = True

        def run(self, value):
            calls.append(value)
            if value == -1:
                raise ValueError("synthetic failure")
            if value == -2:
                raise comfy.model_management.InterruptProcessingException()
            return (value,)

    monkeypatch.setitem(nodes.NODE_CLASS_MAPPINGS, "ArisuCacheProbe", Output)
    monkeypatch.setattr(workbench_execution, "_pending", {})
    monkeypatch.setattr(workbench_execution, "_adapter", None)
    monkeypatch.setattr(execution.PromptExecutor, "execute_async", execution.PromptExecutor.execute_async)
    messages = []
    server = SimpleNamespace(client_id=None, last_node_id=None, send_sync=lambda *args: messages.append(args))
    video = {"v": {"class_type": "ArisuCacheProbe", "inputs": {"value": 1}}}

    def execute(graph: Dict[str, Any], prompt_id: str, extra_data: Dict[str, Any], outputs: List[str]) -> Any:
        result = runner.execute(graph, prompt_id, extra_data, outputs)
        # ComfyUI 0.48 returns the queue result. Earlier versions store it on the executor.
        return result if hasattr(execution, "PromptRun") else runner

    async def check_overlapping_video(runner: execution.PromptExecutor):
        cached = runner.caches
        baseline = calls.count(1)
        waiting, resume = asyncio.Event(), asyncio.Event()

        class Paused(Output):
            async def run(self, value: int) -> Tuple[int]:
                waiting.set()
                await resume.wait()
                return super().run(value)

        monkeypatch.setitem(nodes.NODE_CLASS_MAPPINGS, "ArisuPausedProbe", Paused)
        graph = {"w": {"class_type": "ArisuPausedProbe", "inputs": {"value": 4}}}
        job = Generation("overlap", "w", "workflow", {}, {}, tmp_path, graph)
        workbench_execution.register("overlap", job, graph)
        task = asyncio.create_task(runner.execute_async(graph, "overlap", {}, ["w"]))
        try:
            await waiting.wait()
            await runner.wait_for_start()
            concurrent = await runner.execute_async(video, "concurrent-video", {}, ["v"])
            assert concurrent.success and calls.count(1) == baseline
        finally:
            resume.set()
        motion = await task
        assert motion.success and calls[-1] == 4 and runner.caches is cached

    for policy in (execution.CacheType.CLASSIC, execution.CacheType.LRU, execution.CacheType.RAM_PRESSURE):
        runner = execution.PromptExecutor(server, cache_type=policy, cache_args={"lru": 8, "ram": 0, "ram_inactive": 0})
        assert execute(video, "video", {}, ["v"]).success
        cached = runner.caches
        baseline = calls.count(1)
        if hasattr(execution, "PromptRun"):
            asyncio.run(asyncio.wait_for(check_overlapping_video(runner), timeout=10))
        for value, event in ((2, "execution_success"), (-1, "execution_error"), (-2, "execution_interrupted")):
            graph = {"w": {"class_type": "ArisuCacheProbe", "inputs": {"value": value}}}
            job = Generation("motion", "w", "workflow", {}, {}, tmp_path, graph)
            workbench_execution.register("motion", job, graph)
            workbench_execution.install()
            motion = execute(graph, "motion", {}, ["w"])
            assert runner.caches is cached and motion.success == (value == 2)
            assert motion.status_messages[-1][0] == event
            assert execute(video, "video-again", {}, ["v"]).success and calls.count(1) == baseline
        # A copied graph cannot use a registered capability; no node executes.
        workbench_execution.register("motion", job, graph)
        before = list(calls)
        rejected = execute(dict(graph), "motion", {"client_id": "requester"}, ["w"])
        assert not rejected.success and calls == before and runner.caches is cached
        assert rejected.history_result == {"outputs": {}, "meta": {}} and job.prepared.is_set()
        [(event, error)] = rejected.status_messages
        assert event == "execution_error" and error["prompt_id"] == "motion" and messages[-1] == (event, error, "requester")
        # A browser marker alone cannot trigger isolation.
        ordinary = {"o": {"class_type": "ArisuCacheProbe", "inputs": {"value": 3}}}
        assert execute(ordinary, "unregistered", {"workbench": True}, ["o"]).success
        assert calls[-1] == 3 and runner.caches is cached

    with monkeypatch.context() as changed:
        changed.setattr(execution.PromptExecutor, "execute_async", lambda *args: None)
        with pytest.raises(ValueError, match="unavailable"):
            workbench_execution.register("unsupported", job, graph)
    assert "unsupported" not in workbench_execution._pending

    # The authorized loader names its selected file. The private graph freezes that selection
    # even if another take for the same slot appears before the loader actually executes.
    roots = {name: str(tmp_path / name) for name in ("input", "output")}
    chain = Path(roots["output"]) / "clips"
    chain.mkdir(parents=True)
    Path(roots["input"]).mkdir()
    node_type = "MiniMaxH3MotionContextLoadLatent"

    def write_header(path: Path, prompt: Optional[str]):
        raw = json.dumps({"__metadata__": {"prompt": prompt} if prompt is not None else {}}).encode()
        path.write_bytes(len(raw).to_bytes(8, "little") + raw)

    def identify(latent_path: str, clip_index: int, folder: str, stock_format: bool) -> str:
        assert clip_index > 0, "the first clip has no previous file to identify"
        selected = Path(roots[folder]) / latent_path
        if selected.is_dir():
            selected = selected / f"approved_{clip_index:05}.safetensors"
        return f"{selected}:{selected.stat().st_mtime_ns}:owned" + (":stock" if stock_format else "")

    class LoadSlot:
        @classmethod
        def INPUT_TYPES(cls):
            return {"required": {"latent_path": ("STRING",), "clip_index": ("INT",), "folder": ("STRING",), "stock_format": ("BOOLEAN",)}}

        IS_CHANGED = staticmethod(identify)
        RETURN_TYPES = ("LATENT",)
        FUNCTION = "load"

        def load(self, latent_path, clip_index, folder, stock_format):
            return ({"loaded_file": Path(roots[folder]) / latent_path},)

    monkeypatch.setitem(nodes.NODE_CLASS_MAPPINGS, node_type, LoadSlot)

    def capture(path: str, index: int = 2, folder: str = "output", stock: bool = False) -> Tuple[Generation, Any]:
        graph = {
            "w": {"inputs": {"context_latent": ["r", 0]}},
            "r": {"class_type": "Reroute", "inputs": {"value": ["l", 0]}},
            "l": {
                "class_type": node_type,
                "inputs": {"latent_path": ["p", 0], "clip_index": ["i", 0], "folder": folder, "stock_format": stock},
            },
            "p": {"class_type": "PrimitiveString", "inputs": {"value": path}},
            "i": {"class_type": "PrimitiveInt", "inputs": {"value": index}},
        }
        job = Generation("job", "w", "workflow", {}, {}, tmp_path, graph, roots=roots, cpu_context=True)
        pinned = workbench_execution._pin_motion_source(job, graph)
        job.previous_prompt, _ = workbench_execution.motion_metadata(job)
        return job, pinned

    slot = chain / "approved_00002.safetensors"
    text = "  还在推门。\r\n"
    write_header(slot, text)
    write_header(chain / "rejected_00002_.safetensors", "A different run.")
    received = []

    class Receive:
        @classmethod
        def INPUT_TYPES(cls):
            return {"required": {"context_latent": ("LATENT",)}}

        RETURN_TYPES = ()
        FUNCTION = "receive"
        OUTPUT_NODE = True

        def receive(self, context_latent):
            queued.previous_prompt, _ = workbench_execution.motion_metadata(queued)
            received.append((context_latent["loaded_file"], queued.previous_prompt))
            return ()

    monkeypatch.setitem(nodes.NODE_CLASS_MAPPINGS, "ArisuReceiveProbe", Receive)
    graph = {
        "w": {"class_type": "ArisuReceiveProbe", "inputs": {"context_latent": ["l", 0]}},
        "l": {"class_type": node_type, "inputs": {"latent_path": "clips", "clip_index": 2, "stock_format": False, "folder": "output"}},
    }
    queued = Generation("queued", "w", "workflow", {}, {}, tmp_path, graph, roots=roots, cpu_context=True)
    workbench_execution.register("queued", queued, graph)
    assert execute(graph, "queued", {}, ["w"]).success
    assert received == [(slot, text)] and graph["l"]["inputs"]["latent_path"] == "clips"
    selected, pinned = capture("clips", stock=True)
    assert selected.previous_prompt == text and pinned["l"]["inputs"]["latent_path"] == "clips/" + slot.name
    assert selected.graph["l"]["inputs"]["latent_path"] == ["p", 0]
    # Replacing the same filename between latent load and metadata use cannot attach the new text to old frames.
    replacement = chain / "replacement"
    write_header(replacement, "Second take.")
    replacement.replace(slot)
    assert workbench_execution.motion_metadata(selected) == (None, 0)
    assert capture("clips/" + slot.name)[0].previous_prompt == "Second take."
    assert capture("absent", 0)[0].motion_source is None
    upload = Path(roots["input"]) / "renamed-take"
    for value in (None, "", "  ", "\x00", "\ud800", "字" * 65537, "字" * 65536):
        write_header(upload, value)
        assert capture(str(upload), folder="input")[0].previous_prompt == (value if value and len(value) == 65536 else None)
    # A selected slot symlink must stay inside the loader's built-in root, including after resolution.
    outside = tmp_path / "elsewhere.safetensors"
    write_header(outside, "outside")
    slot.unlink()
    slot.symlink_to(outside)
    for path in ("clips", str(outside), "../elsewhere.safetensors"):
        with pytest.raises(ValueError):
            capture(path)
    for older in (lambda **options: "old opaque fingerprint", lambda latent_path, clip_index: "old signature"):
        monkeypatch.setitem(nodes.NODE_CLASS_MAPPINGS, node_type, SimpleNamespace(IS_CHANGED=older))
        legacy, ordinary = capture(str(upload), folder="input")
        assert legacy.previous_prompt is None and ordinary is legacy.graph
