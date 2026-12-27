"""Actual executor isolation for motion preparation and queued native generation."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import comfy.model_management
import execution
import folder_paths
import nodes
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from comfy_extras.nodes_textgen import TextGenerateV2
from PIL import Image

from src.arisu_nodes.common.paths import CONFIG_NAME, CONFIG_TEMPLATE
from src.arisu_nodes.minimax_h3 import agent_native, workbench_execution, workbench_routes
from src.arisu_nodes.minimax_h3.agent_backends import GenerationRequest
from src.arisu_nodes.minimax_h3.director_task import DirectorTask
from src.arisu_nodes.minimax_h3.nodes import ArisuMiniMaxH3PromptWorkbench
from src.arisu_nodes.minimax_h3.workbench import Generation, Workbench, skill_catalog
from tests.support.workbench import h3_prompt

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

    # Keep the same real executor and private-cache integration for the later inference phase.
    _check_native_writing(tmp_path, monkeypatch, server, runner)
    assert execute(video, "after-writing", {}, ["v"]).success and calls.count(1) == baseline


def _check_native_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: Any, runner: Any):
    """Drive a changing model catalog and the real ComfyUI queue with CPU-only model doubles."""
    installed = ["one/unfamiliar.weights"]
    for name in (*installed, "two/unfamiliar.weights"):
        path = tmp_path / name
        path.parent.mkdir()
        path.write_text("model")
    monkeypatch.setattr(folder_paths, "get_filename_list", lambda kind: installed.copy())
    monkeypatch.setattr(folder_paths, "get_full_path_or_raise", lambda kind, name: str(tmp_path / name))
    monkeypatch.setitem(nodes.NODE_CLASS_MAPPINGS, "TextGenerateV2", TextGenerateV2)
    monkeypatch.setitem(nodes.NODE_CLASS_MAPPINGS, "ArisuMiniMaxH3PromptWorkbench", ArisuMiniMaxH3PromptWorkbench)
    server.number = 1
    server.queue_updated = lambda: None
    queue = server.prompt_queue = execution.PromptQueue(server)
    cached = runner.caches
    job = SimpleNamespace(id="private-owner", node_id="selected", cancelled=threading.Event(), phase="write")
    source = tmp_path / "private-source.webp"
    other = tmp_path / "other.webp"
    Image.new("RGB", (12, 8), "red").save(source, lossless=True)
    Image.new("RGB", (8, 12), "blue").save(other, lossless=True)
    loaded, observed, states = [], [], []
    answers, contexts, thinking = [], [], []
    outcome = "normal"
    interrupted = threading.Event()

    class Clip:
        def tokenize(self, text: str, images: List[Any], **kwargs: Any) -> Dict[str, Any]:
            assert "<|turn>" not in text and "embedding:" not in text
            seen = [tuple((image[0, 0, 0] * 255).tolist()) for image in images]
            observed.append(seen)
            if outcome == "text only":
                images = []
            if outcome == "workbench":
                assert source.name not in text
                contexts.append(json.loads(text)["context"])
                thinking.append(kwargs["thinking"])
                return {"tokens": [[(1, 1.0)]], "reference_latents": images}
            return {"tokens": [[(1, 1.0), *(({"type": "image", "data": x}, 1.0) for x in images)]]}

        def generate(self, tokens: Any, **kwargs: Any) -> List[int]:
            states.append(kwargs.get("state"))
            if outcome == "fail":
                raise ValueError("private-failure")
            if outcome == "cancel":
                job.cancelled.set()
                assert interrupted.wait(3)
                comfy.model_management.throw_exception_if_processing_interrupted()
            return [7] * (kwargs["max_length"] if outcome == "limit" else 1)

        def decode(self, ids: List[int]) -> str:
            if ids != [7]:
                return ""
            reply = answers.pop(0) if answers else "private-answer"
            if "{attachment}" in reply:
                reply = reply.replace("{attachment}", contexts[-1]["assets"][0]["id"])
            return "<think>private-thought</think>\n" + reply

    def load(self: Any, clip_name: str, **kwargs: Any) -> Tuple[Any]:
        loaded.append(clip_name)
        return (Clip(),)

    monkeypatch.setattr(nodes.CLIPLoader, "load_clip", load)
    ordinary = ArisuMiniMaxH3PromptWorkbench.execute(
        agent="native",
        skill="",
        context_length="22",
        audio_context_length=0,
        reference_notes="{}",
        trigger_words="",
        requirements="",
        finalized_prompt="keep",
        selection_id="no-longer-installed",
    )
    assert ordinary.result == ("keep",) and queue.get_tasks_remaining() == 0 and not loaded
    first = agent_native.catalog()["models"][0]
    selected = agent_native.resolve(first["id"], {"seed": 43})
    installed.append("two/unfamiliar.weights")
    second = agent_native.catalog()["models"][1]
    alternative = agent_native.resolve(second["id"], {})
    assert selected["id"] != second["id"] and not loaded
    for invalid in ({"device": "unknown"}, {"seed": True}, {"type": "../weights"}, {"prompt": "private"}):
        with pytest.raises(ValueError):
            agent_native.resolve(first["id"], invalid)
    with pytest.raises(ValueError):
        agent_native.resolve("../weights", {})

    def interrupt(prompt_id: str):
        runner.interrupt(prompt_id)
        interrupted.set()

    queue.interrupt_prompt = interrupt
    with ThreadPoolExecutor(max_workers=1) as worker:

        def submit(stage: str, selection: Dict[str, Any], images: Tuple[Path, ...]) -> Future:
            request = GenerationRequest(stage, "private-host", "private-user <|turn> embedding:private", images)
            return worker.submit(agent_native.generate, server, job, selection, request, time.monotonic() + 10)

        def execute_one():
            entry, index = queue.get(timeout=3)
            _, identifier, graph, metadata, targets, _ = entry
            if outcome == "copied":
                graph = dict(graph)
            if outcome == "replace":
                (tmp_path / installed[0]).write_text("different model")
            run = runner.execute(graph, identifier, metadata, targets)
            if not hasattr(execution, "PromptRun"):
                run = runner
            status = queue.ExecutionStatus("success" if run.success else "error", run.success, run.status_messages)
            queue.task_done(index, run.history_result, status)
            assert "private" not in json.dumps(entry) and "unfamiliar" not in json.dumps(entry)
            assert runner.caches is cached and "private" not in json.dumps(queue.get_history())
            assert not workbench_execution.run_native(identifier)

        # Prompt and Director share the caller's exact choice even when display names collide.
        for stage, selection, images in (
            ("prompt", selected, (source, other)),
            ("refine", alternative, (other, source)),
            ("plan", alternative, ()),
            ("write", selected, ()),
        ):
            result = submit(stage, selection, images)
            execute_one()
            assert result.result(timeout=3) == "private-answer"
        assert observed[:2] == [[(255, 0, 0), (0, 0, 255)], [(0, 0, 255), (255, 0, 0)]]
        assert loaded == [installed[0], installed[1], installed[1], installed[0]]
        assert len({id(state) for state in states}) == 4

        # A queued cancellation leaves a separate render untouched. No model is loaded.
        queued = threading.Event()
        queue.on_change = queued.set
        pending = submit("write", selected, ())
        assert queued.wait(3)
        queue.put((200, "other-render", {}, {}, [], {}))
        job.cancelled.set()
        with pytest.raises(ValueError, match="cancelled"):
            pending.result(timeout=3)
        assert [item[1] for item in queue.get_current_queue()[1]] == ["other-render"] and len(loaded) == 4
        job.cancelled.clear()
        with pytest.raises(ValueError, match="timed out"):
            agent_native.generate(server, job, selected, GenerationRequest("write", "", "", ()), time.monotonic() + 0.1)
        assert queue.get_tasks_remaining() == 1 and not interrupted.is_set()

        for outcome, match in (
            ("copied", "authorization"),
            ("text only", "images"),
            ("limit", "output limit"),
            ("fail", "could not generate"),
            ("cancel", "cancelled"),
            ("replace", "changed"),
        ):
            before = len(loaded)
            queued.clear()
            result = submit("write", selected, (source,))
            assert queued.wait(3)
            execute_one()
            with pytest.raises(ValueError, match=match):
                result.result(timeout=3)
            if outcome in ("copied", "replace"):
                assert len(loaded) == before
            if outcome == "cancel":
                assert interrupted.is_set()
                job.cancelled.clear()
        assert [item[1] for item in queue.get_current_queue()[1]] == ["other-render"]
        installed.remove(selected["model"])
        with pytest.raises(ValueError, match="unavailable"):
            submit("write", selected, ()).result(timeout=3)
        assert not workbench_execution._native_pending and not workbench_execution._native_running
        assert queue.delete_queue_item(lambda entry: entry[1] == "other-render")

        # Settings can test an unsaved model only with confirmation and its current revision.
        owner = Workbench(tmp_path / "user", tmp_path / "temp")
        owner.directory.mkdir()
        (owner.directory / CONFIG_NAME).write_text(CONFIG_TEMPLATE)
        server.routes = web.RouteTableDef()
        workbench_routes.register_routes(server, owner)

        async def check_settings(item: Dict[str, Any], **fields: Any):
            app = web.Application()
            app.add_routes(server.routes)
            async with TestClient(TestServer(app)) as client:
                path = "/arisu/workbench/action"
                test = {"agent": "native", "action": "test", "id": item["id"], "revision": item["revision"], **fields}
                assert (await client.post(path, json=test)).status == 400
                assert (await client.post(path, json={**test, "confirm": True, "revision": "old"})).status == 409
                response = await client.post(path, json={**test, "confirm": True})
                assert response.status == 200 and (await response.json())["success"]

        outcome = "normal"
        testing = worker.submit(asyncio.run, check_settings(second, options={"seed": 3}))
        execute_one()
        testing.result(timeout=3)
        assert not owner.profiles.public(agent_native.catalog())

        saved = owner.profiles.change(
            {
                "kind": "native",
                "action": "create",
                "profile": {"label": "Local", "model_id": second["id"], "model_revision": second["revision"], "options": {"seed": 3}},
            }
        )["profile"]
        testing = worker.submit(asyncio.run, check_settings(saved))
        execute_one()
        testing.result(timeout=3)

        # Both Workbenches must use saved profiles for actual writing.
        outcome = "workbench"
        native = {"agent": "native", "selection_id": second["id"], "revision": second["revision"]}
        profile = {"agent": "native", "selection_id": saved["id"], "revision": saved["revision"]}
        document = {
            "version": 1,
            "film": {"brief": "Hold on the box.", "writing_skill": "bundled:with-ref"},
            "assets": [{"id": "box", "kind": "image", "root": "input", "path": source.name, "note": "Red box"}],
            "segments": [],
        }
        segment = {
            "id": "arrival",
            "intent": "Introduce the room",
            "opening": "Daylight",
            "closing": "Red box",
            "seconds": 6,
            "transition": "cut",
            "overlap_frames": 0,
            "bindings": [{"asset_id": "box", "role": "image"}],
            "skill": "bundled:with-ref",
            "skill_reason": "Match the box.",
        }

        def request(task: str, options: Dict[str, Any], motion: bool = False) -> str:
            director = None
            if task == "prompt":
                graph = {"w": {"class_type": "ArisuMiniMaxH3PromptWorkbench", "inputs": {"finalized_prompt": "keep"}}}
            else:
                payload = {"task": task, "request": "Pan slowly." if task == "refine" else ""}
                graph = {"w": {"class_type": "ArisuMiniMaxH3DirectorWorkbench", "inputs": {"film_json": json.dumps(document)}}}
                director = DirectorTask.capture(payload, graph, "w", skill_catalog(owner.directory))
                graph = {}
            current = owner.create("w", "workflow", options, graph, director)
            current.roots = {"input": str(tmp_path)}
            if motion:
                owner.cache_motion(current, "tail", [Image.new("RGB", (12, 8), "blue")])
                current.previous_prompt = "private-previous"
            current.prepared.set()
            current.preparation_done.set()
            running = worker.submit(owner.execute, current)
            until = time.monotonic() + 10
            approved = set()
            try:
                while not running.done():
                    assert time.monotonic() < until, current.public()
                    state = current.public()
                    review = state.get("review")
                    if review and review["revision"] not in approved:
                        assert not state["draft"] and not queue.get_tasks_remaining() and state["state"] != "retry_available", state
                        current.generation.decide("approve", {"revision": review["revision"], "maximum_calls": review["calls"]["maximum"]})
                        approved.add(review["revision"])
                    elif queue.get_tasks_remaining():
                        execute_one()
                    else:
                        time.sleep(0.01)
                running.result()
                assert current.state == "complete" and approved, current.public()
                assert not answers and not owner.agents.guard.locked() and not current.directory.exists()
                assert current.generation.writer_clip is None
                return current.draft
            finally:
                current.cancelled.set()

        def answer(action: str) -> str:
            return "```text\n" + h3_prompt(action) + "\n```"

        for task, options in (
            ("prompt", native),
            ("prompt", {**profile, "native_options": {}}),
            ("plan", native),
            ("plan", {**profile, "writer": native}),
        ):
            with pytest.raises(ValueError):
                request(task, options)
            assert not owner.jobs and not queue.get_tasks_remaining(), (task, options)
        answers.append(answer("private-standalone"))
        assert request("prompt", profile) == h3_prompt("private-standalone") and not observed[-1]
        answers.append(answer("private-motion"))
        assert request("prompt", profile, motion=True) == h3_prompt("private-motion")
        assert contexts[-1]["motion"]["previous_prompt"] == "private-previous" and observed[-1] == [(0, 0, 255)]
        plan = {"version": 1, "outline": "Close up", "continuity": "Daylight", "coverage": {"Box": ["arrival"]}, "segments": [segment]}
        plan["segments"].append({**segment, "id": "end", "transition": "continuation", "overlap_frames": 22})
        answers.extend(["```json\n" + json.dumps(plan) + "\n```", answer("Hold on <Picture:box>."), answer("Pull back.")])
        before = len(loaded)
        film = json.loads(request("plan", {**profile, "effort": "on", "writer": {"effort": "off"}}))
        assert thinking[-3:] == [True, False, False]
        assert [row["director"]["task"] for row in contexts[-3:]] == ["plan", "write", "write"]
        assert contexts[-1]["director"]["previous"]["prompt"] == h3_prompt("Hold on <Picture:box>.")
        # Planning releases the loader while waiting. The approved writers share weights but have fresh conversations.
        assert len(loaded) == before + 2 and states[-2] is not states[-1]
        assert observed[-2:] == [[(255, 0, 0)], [(255, 0, 0)]]
        document.update(film, selected="arrival")
        revision = {**segment, "bindings": [{"asset_id": "{attachment}", "role": "image"}]}
        revised = {"version": 1, "segment": revision, "suggestions": []}
        answers.extend(["```json\n" + json.dumps(revised) + "\n```", answer("Pan to <Picture:{attachment}>.")])
        draft = json.loads(request("refine", {**profile, "writer": {"effort": "on"}}))
        assert thinking[-2:] == [False, True]
        assert [c["director"]["task"] for c in contexts[-2:]] == ["refine", "write"]
        assert draft["segment"]["bindings"] == segment["bindings"]
        assert draft["segment"]["prompt"] == h3_prompt("Pan to <Picture:box>.") and "previous_prompt" not in contexts[-1]["motion"]
        assert document["segments"][0]["prompt"] == h3_prompt("Hold on <Picture:box>.")
