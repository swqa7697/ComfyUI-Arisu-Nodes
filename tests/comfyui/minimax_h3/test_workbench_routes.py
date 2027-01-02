"""HTTP regression for explicit Workbench actions and preparation admission."""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import shutil
import threading
import uuid
import wave
from copy import deepcopy
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from src.arisu_nodes.common.media import revision_for
from src.arisu_nodes.common.paths import CONFIG_NAME, CONFIG_TEMPLATE, read_configuration
from src.arisu_nodes.minimax_h3 import agent_api, agent_instructions, workbench_routes
from src.arisu_nodes.minimax_h3.agent_backends import GenerationResult
from src.arisu_nodes.minimax_h3.agent_docker import ASSETS, IMAGE_SOURCE_LABEL, POLICY_REVISION, image_source_digest
from src.arisu_nodes.minimax_h3.workbench import Workbench
from tests.support.media import make_audio, make_av, make_video
from tests.support.workbench import cli_image, h3_prompt

pytestmark = pytest.mark.comfyui


def test_workbench_routes_reject_untrusted_requests_and_queue_only_preparation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    owner = Workbench(tmp_path / "user", tmp_path / "cache")
    real_status = owner.agents.status
    image = cli_image(tmp_path, monkeypatch)
    status = {"docker": True, "agents": {"codex": {**image, "ready": True, "selection": {"model": "test", "effort": "medium"}}}}
    monkeypatch.setattr(owner.agents, "status", lambda *args: status)
    queued = []
    server = SimpleNamespace(routes=web.RouteTableDef(), number=0, prompt_queue=SimpleNamespace(put=queued.append), app=None)

    async def validate(identifier, graph, targets):
        assert set(graph) == {"w", "l", "v"} and targets == ["w"]
        assert graph["w"]["inputs"]["prepare_job"] in owner.jobs
        return True, None, targets, {}

    monkeypatch.setattr(workbench_routes.execution, "validate_prompt", validate)

    def execute(job):
        job.state = "complete"
        job.draft = "review me"
        owner.agents.guard.release()

    real_execute = owner.execute
    monkeypatch.setattr(owner, "execute", execute)
    workbench_routes.register_routes(server, owner)

    async def scenario():
        # Match ComfyUI's AppRunner. TestServer otherwise cancels handlers on disconnect.
        application = web.Application(handler_args={"handler_cancellation": False})
        application.add_routes(server.routes)
        async with TestClient(TestServer(application)) as client:
            response = await client.get("/arisu/workbench/status")
            assert response.status == 200
            assert (await response.json())["skills"] == [
                {"id": "bundled:no-ref", "name": "no-ref", "source": "bundled"},
                {"id": "bundled:with-ref", "name": "with-ref", "source": "bundled"},
            ]
            owner.agents.begin_logs("codex", "login")
            owner.agents.log("https://example.test/device CODE")
            response = await client.get("/arisu/workbench/logs")
            page = await response.json()
            assert page["lines"] == ["https://example.test/device CODE"] and response.headers["Cache-Control"] == "no-store"
            response = await client.get("/arisu/workbench/logs", params={"session": page["session"], "cursor": str(page["cursor"])})
            assert not (await response.json())["lines"]
            for cursor in ("-1", "bad"):
                response = await client.get("/arisu/workbench/logs", params={"cursor": cursor})
                assert response.status == 400
            for headers, data, code in (
                ({"Content-Type": "text/plain"}, "{}", 415),
                ({"Content-Type": "application/json", "Origin": "https://foreign.invalid"}, "{}", 403),
                ({"Content-Type": "application/json"}, "{", 400),
                ({"Content-Type": "application/json"}, BytesIO(b" " * (1024 * 1024 + 1)), 413),
            ):
                response = await client.post("/arisu/workbench/action", data=data, headers=headers)
                assert response.status == code
            response = await client.post("/arisu/workbench/action", json={"agent": "codex", "action": "shell"})
            assert response.status == 400
            response = await client.post("/arisu/workbench/action", json={"agent": "codex", "action": "remove"})
            assert response.status == 400
            graph = {
                "w": {"class_type": "ArisuMiniMaxH3PromptWorkbench", "inputs": {"finalized_prompt": "keep"}},
                "s": {"class_type": "KSampler", "inputs": {"x": ["w", 0]}},
            }
            entered, finish = threading.Event(), threading.Event()

            def inspect_agent(*args: Any, **kwargs: Any) -> Dict[str, Any]:
                entered.set()
                assert finish.wait(5)
                return {
                    "instructions": image["instructions"],
                    "authenticated": True,
                    "policy_ready": True,
                    "policy_revision": POLICY_REVISION,
                    "models": [{"id": "test", "efforts": ["medium"]}],
                }

            with monkeypatch.context() as local:
                local.setattr(owner.agents, "status", real_status)
                local.setattr(shutil, "which", lambda name: "/test/docker")
                labels = {"org.arisu.workbench.policy": str(POLICY_REVISION)}
                local.setattr(
                    owner.agents,
                    "command",
                    lambda args, **kwargs: (
                        json.dumps([{"Id": image["image_id"], "Config": {"Labels": labels}}])
                        if args[:2] == ["image", "inspect"]
                        else "linux"
                    ),
                )
                local.setattr(owner.agents, "owned", lambda kind, name: name in (owner.agents.image("codex"), owner.agents.volume("codex")))
                # A previously installed image has the current policy but no fingerprint.
                # Both settings and direct callers get the same recovery action before a job exists.
                local.setattr(owner.agents, "invoke", lambda *args: pytest.fail("legacy image executed"))
                outdated = await (await client.get("/arisu/workbench/status")).json()
                provider = outdated["agents"]["codex"]
                assert provider["installed"] and provider["update_required"] and not provider["ready"]
                assert "Codex" in provider["error"] and "Update CLI" in provider["error"]
                for cached in (outdated, status):
                    # Even a recent successful discovery cannot authorize a stale image at admission.
                    owner.agents._status = cached
                    response = await client.post(
                        "/arisu/workbench/generate", json={"node_id": "w", "workflow": "tab", "prompt": graph, "options": {}}
                    )
                    assert response.status == 400 and (await response.json())["error"] == provider["error"]
                    assert not owner.jobs and not queued and not owner.temp.exists() and not owner.agents.guard.locked()

                # A readiness probe after the update must delay the first click, not reject it as busy.
                labels[IMAGE_SOURCE_LABEL] = image_source_digest("codex")
                owner.agents._checked = 0
                local.setattr(owner.agents, "invoke", inspect_agent)
                owner.agents._status = status
                probe = asyncio.create_task(client.get("/arisu/workbench/status"))
                assert await asyncio.to_thread(entered.wait, 2)
                request = asyncio.create_task(
                    client.post("/arisu/workbench/generate", json={"node_id": "w", "workflow": "tab", "prompt": graph, "options": {}})
                )
                try:
                    await asyncio.sleep(0.05)
                    assert not request.done(), "generation rejected an in-progress readiness probe"
                finally:
                    finish.set()
                    await probe
                    response = await request
            monkeypatch.setattr(owner.agents, "require_current_image", lambda agent: image["image_id"])
            assert response.status == 202
            identifier = (await response.json())["id"]
            assert not queued and (await response.json())["prompt_id"] is None
            await asyncio.sleep(0.01)
            response = await client.get("/arisu/workbench/jobs/" + identifier)
            assert (await response.json())["draft"] == "review me"
            # Both nodes use the settings action and capture the provider selection at admission.
            owner.directory.mkdir()
            (owner.directory / CONFIG_NAME).write_text(CONFIG_TEMPLATE)
            with monkeypatch.context() as local:
                model = {"id": "test", "efforts": ["medium"], "context_windows": [256000, 500000], "default_context_window": 256000}
                local.setattr(owner.agents, "status", real_status)
                local.setattr(shutil, "which", lambda name: "/test/docker")
                local.setattr(owner.agents, "command", lambda *args, **kwargs: "linux")
                local.setattr(owner.agents, "owned", lambda *args: True)
                catalogue = {"authenticated": True, "policy_ready": True, "policy_revision": POLICY_REVISION, "models": [model]}
                local.setattr(owner.agents, "invoke", lambda *args, **kwargs: {**catalogue, "instructions": image["instructions"]})
                legacy = real_status(refresh=True)["agents"]["grok"]["selection"]
                assert legacy == {"model": "test", "effort": "medium"}
                configure = {"agent": "grok", "action": "configure", **legacy}
                action = "/arisu/workbench/action"
                assert (await client.post(action, json={**configure, "context_window": 500000})).status == 200
                assert read_configuration(owner.directory)["workbench"]["grok"]["context_window"] == 500000
                for agent, invalid in (("grok", 128000), ("grok", "500000"), ("grok", 500000.0), ("grok", True), ("codex", 500000)):
                    assert (await client.post(action, json={**configure, "agent": agent, "context_window": invalid})).status == 400
                pending = await client.post(
                    "/arisu/workbench/generate",
                    json={"node_id": "w", "workflow": "grok-tab", "prompt": graph, "options": {"agent": "grok"}},
                )
                assert pending.status == 202
                job = owner.get((await pending.json())["id"])
                assert job.selection["context_window"] == 500000
                assert await asyncio.to_thread(owner.agents.guard.acquire, True, 5)
                owner.agents.guard.release()
                model["context_windows"] = [256000]
                assert real_status(refresh=True)["agents"]["grok"]["selection"] == legacy
                assert (await client.post(action, json={**configure, "context_window": None})).status == 200
                model["context_windows"] = [256000, 500000]
                assert real_status(refresh=True)["agents"]["grok"]["selection"] == legacy
                assert read_configuration(owner.directory)["workbench"]["grok"]["context_window"] is None
                assert job.selection["context_window"] == 500000
            # Cross the whole Director HTTP/CPU/attachment/review path, replacing only the provider.
            # One director returns the design. Each independent writer receives only the assigned segment.
            root = tmp_path / "media"
            root.mkdir()
            Image.new("RGB", (20, 16), "red").save(root / "prop.png")
            sound = root / "sound.wav"
            make_audio(sound)
            saved_revision = revision_for(sound.stat())
            # Restoring the same audio at its saved location gives it a new filesystem identity.
            restored = root / "restored.wav"
            shutil.copyfile(sound, restored)
            restored.replace(sound)
            make_video(root / "pan.mkv")
            # A delivered take remains valid visual context after its latent has been removed.
            output = tmp_path / "output"
            take = "5aa49518-a24e-4a09-9ba4-a05a34837303"
            footage = output / "film" / "director" / take / "clip_00002_.mkv"
            footage.parent.mkdir(parents=True)
            make_video(footage)
            receipt = {
                "project": "film",
                "take": take,
                "video": footage.name,
                "segment": "arrival",
            }
            video_id = "57ee5edb-dac7-4290-aeea-22c86896dbdd"
            custom = owner.directory / "skills" / "handwritten"
            custom.mkdir(parents=True)
            (custom / "SKILL.md").write_text("Write in short sentences.")
            (custom / "changes.txt").write_text("Preserve the approved dialogue.")
            (custom / "workbench.json").write_text(json.dumps({"version": 1, "conditions": {"revision": ["changes.txt"]}}))
            planner = owner.directory / "skills" / "director" / "handwritten"
            planner.mkdir(parents=True)
            (planner / "SKILL.md").write_text("Plan circular stories. See [Arc](arc.md) and [Examples](examples.md).")
            (planner / "arc.md").write_text("Open and close on the brass lock.")
            (planner / "examples.md").write_text("Keep these unused examples private.")
            (planner / "workbench.json").write_text(json.dumps({"version": 1, "tasks": {"plan": ["arc.md"]}}))
            manual = owner.directory / "skills" / "writing" / "story"
            manual.mkdir(parents=True)
            (manual / "SKILL.md").write_text("Write a single story.")
            available = await (await client.get("/arisu/workbench/status")).json()
            assert {entry["id"] for entry in available["director_skills"]} == {"bundled:sequence-director", "custom:handwritten"}
            assert {entry["id"] for entry in available["writing_skills"] if not entry["automatic"]} == {
                "custom:handwritten",
                "custom:story",
            }
            document = {
                "version": 1,
                "film": {
                    "brief": "# Find the red box\n\nKeep  **this**  formatting.",
                    "target_runtime": "2 min",
                    "director_skill": "custom:handwritten",
                    "requirements": ["Open the box"],
                    "triggers": "brass lock",
                    "continuity": "Morning light.",
                },
                "assets": [{"id": "box", "kind": "image", "root": "input", "path": "prop.png", "muted": False, "note": "The brass lock"}],
                "segments": [],
                "selected": "",
                # Earlier versions left these applied fields in a cleared film.
                "outline": "The previous twelve segments",
                "continuity": "The previous ending",
                "coverage": {"An old requirement": []},
            }
            document["assets"].extend(
                [
                    {
                        "id": "motion",
                        "kind": "audio",
                        "root": "input",
                        "path": sound.name,
                        "clip": {"start": 0, "end": 1},
                        "revision": saved_revision,
                    },
                    {
                        "id": video_id,
                        "kind": "video",
                        "root": "input",
                        "path": "pan.mkv",
                        "include_audio": True,
                        "clip": {"start": 0, "end": 1},
                    },
                    {"id": "unused", "kind": "image", "root": "input", "path": "never-opened.png", "muted": True},
                ]
            )
            segments = [
                {
                    "id": "arrival",
                    "intent": "Introduce the room",
                    "opening": "Morning",
                    "closing": "Paused at a desk",
                    "seconds": 8,
                    "transition": "cut",
                    "overlap_frames": 0,
                    "prompt": h3_prompt("Walk into the room.", references=False),
                    "bindings": [],
                    "skill": "bundled:no-ref",
                    "skill_reason": "Original establishing shot.",
                    "skill_locked": False,
                },
                {
                    "id": "opening",
                    "intent": "Open the box",
                    "opening": "Paused at a desk",
                    "closing": "An open box",
                    "seconds": 6,
                    "transition": "continuation",
                    "overlap_frames": 39,
                    "prompt": h3_prompt(f"The lock on <Picture 1> opens.\u2028Hold <Picture:box> during <Video:{video_id}>."),
                    "bindings": [{"asset_id": "box", "role": "first"}, {"asset_id": video_id, "role": "video"}],
                    "skill": "bundled:with-ref",
                    "skill_reason": "Match the lock.",
                    "skill_locked": False,
                },
            ]
            plan = {
                "version": 1,
                "segments": segments,
                "outline": "Arrive and open the box.",
                "continuity": "Morning light.",
                "coverage": {"Show the opening of the red box": ["opening"]},
            }
            calls = []
            writes = []
            retry_once = False

            monkeypatch.syspath_prepend(str(ASSETS))
            cli_context = importlib.import_module("contract").context

            def generate_director(agent: str, directory: Path, skill: Path, selection: Dict[str, Any], *_args: Any) -> str:
                context = cli_context(directory)
                task = context["director"]
                if retry_once:
                    expected = ("grok", "writer", "low") if task["task"] == "write" else ("codex", "planner", "high")
                    assert (agent, selection["model"], selection["effort"]) == expected
                assert context["workbench"] == "director" and "previous_prompt" not in context["motion"]
                assert context["motion"]["notes"] == context["motion"]["audio_notes"] == ""
                assert {path.name for path in directory.iterdir()} == {"context.json", *(a["file"] for a in context["assets"])}
                assert all((skill / name).is_file() for name in context["guide_documents"])
                assert {p.relative_to(skill).as_posix() for p in skill.rglob("*") if p.is_file()} == set(context["guide_documents"])
                assert all("path" not in row for row in task["writing_skills"])
                assert not (skill / "writing").exists()
                if task["task"] == "write":
                    writes.append(task["selected"])
                    assert len(task["segments"]) == len(task["writing_skills"]) == 1
                    [assignment] = task["segments"]
                    assert assignment["skill"] == task["writing_skills"][0]["id"]
                    assert "prompt" not in assignment and "schema" not in task
                    assert {r["id"] for r in task["library"]} == {b["asset_id"] for b in assignment["bindings"]}
                    if task["request"]:
                        assert (skill / "SKILL.md").read_bytes() == (custom / "SKILL.md").read_bytes()
                        assert context["guide_documents"] == ["SKILL.md", "changes.txt"]
                        assert task["original_prompt"] == document["segments"][1]["prompt"]
                        assert task["previous"]["prompt"] == segments[0]["prompt"]
                        if task["request"] == "Slow the action":
                            assert context["references"][0]["inspect"]["asset_ids"] == [context["assets"][0]["id"]]
                            assert context["keyframes"]["first"] is None and context["assets"][0]["role"] == "reference"
                        if task["request"] == "use the footage":
                            assert context["motion"]["present"] and context["assets"][-1]["role"] == "motion"
                        if task["request"] == "hard cut":
                            assert not context["motion"]["present"] and not context["motion"]["stills"]
                            assert all(a["role"] != "motion" for a in context["assets"])
                        return "```text\nOpen <Picture:box> slowly.\n```"
                    scene = next(s for s in plan["segments"] if s["id"] == task["selected"])
                    if not scene["bindings"]:
                        assert not context["assets"] and not context["references"]
                    if retry_once and assignment["id"] == "opening":
                        if not context.get("retry_feedback"):
                            return "```text\n" + h3_prompt("x" * 7001) + "\n```"
                        assert task["previous"]["prompt"] == segments[0]["prompt"]
                    text = scene["prompt"].replace(video_id, video_id.replace("-", "").upper())
                    if scene["bindings"]:
                        text = text.replace("<Picture:box>", f"<Picture:{context['assets'][0]['id']}>")
                    return "```text\n" + text + "\n```"
                calls.append(task["task"])
                assert set(task["film"]).isdisjoint({"requirements", "triggers", "continuity"})
                assert context["requirements"] == ""
                assert context["assets"][0]["note"] == "The brass lock" and "root" not in task["library"][0]
                assert {row["id"] for row in task["library"]} == (
                    {"box", "motion", video_id} if task["task"] == "plan" else {"box", video_id}
                )
                assert (directory / context["assets"][0]["file"]).is_file()
                catalog = {row["id"]: row for row in task["writing_skills"]}
                assert "schema" in task
                if task["task"] == "plan":
                    assert (skill / "SKILL.md").read_bytes() == (planner / "SKILL.md").read_bytes()
                    assert "arc.md" in context["guide_documents"]
                    assert "examples.md" not in context["guide_documents"]
                    assert context["motion"]["context_length"] == context["motion"]["audio_context_length"] == 0
                    assert (task["segments"], task["outline"], task["continuity"], task["coverage"]) == ([], "", "", {})
                    assert task["film"]["target_runtime"] == "2 min"
                    assert task["film"]["brief"] == (
                        "# Find the red box\n\nKeep  **this**  formatting.\n\nRequired story elements:\nOpen the box"
                        "\n\nTrigger words:\nbrass lock\n\nContinuity:\nMorning light."
                    )
                    assert set(catalog) == {"bundled:no-ref", "bundled:with-ref"}
                    for rows in (task["library"], context["references"]):
                        assert not next(row for row in rows if row["id"] == video_id)["include_audio"]
                    # The provider copies image and video still IDs from its attachments. Those
                    # identify exact sources only within this job; the saved draft needs stable IDs.
                    attachments = {asset["resource_id"]: asset["id"] for asset in context["assets"]}
                    assert attachments["box"] != "box" and attachments[video_id] != video_id
                    response = deepcopy(plan)
                    for scene in response["segments"]:
                        scene["bindings"] = [{**b, "asset_id": attachments[b["asset_id"]]} for b in scene["bindings"]]
                        del scene["prompt"], scene["skill_locked"]
                    return "```json \t\r\n" + json.dumps(response, ensure_ascii=False) + "\r\n```"
                assert task["selected"] == "opening" and task["segments"][0]["id"] == "arrival"
                assert task["film"]["brief"] == document["film"]["brief"] and task["coverage"] == plan["coverage"]
                assert set(catalog) == {"custom:handwritten"}
                assert (skill / "SKILL.md").read_bytes() != (custom / "SKILL.md").read_bytes()
                assert context["motion"]["present"] == (task["request"] in ("use the footage", "bind the tail", "hard cut"))
                # Refining an unrendered continuation uses the same clock as refining it with footage.
                assert (context["motion"]["context_length"], context["motion"]["audio_context_length"]) == (39, 56)
                if context["motion"]["present"]:
                    stills = context["motion"]["stills"]
                    assert [s["timestamp"] for s in stills] == pytest.approx([0, 0.5], abs=0.002)
                    by_id = {a["id"]: a for a in context["assets"]}
                    for still, red in zip(stills, (11, 23), strict=True):
                        asset = by_id[still["asset_id"]]
                        assert asset["role"] == "motion"
                        with Image.open(directory / asset["file"]) as frame:
                            assert frame.getpixel((0, 0)) == (red, 0, 0)
                if task["request"] == "more":
                    return "x" * (256 * 1024 + 33)
                replacement = {**segments[1], "prompt": "Open <Picture:box> slowly.", "skill": "custom:handwritten"}
                if task["request"] == "Slow the action":
                    preview = context["keyframes"]["first"]["asset_id"]
                    replacement.update(
                        seconds=9, bindings=[{"asset_id": preview, "role": "image"}], prompt=f"Open <Picture:{preview}> slowly."
                    )
                if task["request"] == "hard cut":
                    replacement.update(transition="cut", overlap_frames=0)
                if task["request"] == "zoom":
                    crop = {"left": 0, "top": 0, "width": 1000, "height": 1000}
                    replacement["bindings"] = [{**replacement["bindings"][0], "crop": crop}]
                if task["request"] == "long chime":
                    replacement["bindings"] = [
                        *replacement["bindings"],
                        {"asset_id": "motion", "role": "audio", "clip": {"start": 0, "end": 120}},
                    ]
                if task["request"] in ("unknown", "unused", "bind the tail"):
                    identifier = context["motion"]["stills"][0]["asset_id"] if task["request"] == "bind the tail" else task["request"]
                    role = "image" if task["request"] == "unused" else "audio"
                    replacement.update(bindings=[{"asset_id": identifier, "role": role}], prompt="The bell rings.")
                if task["request"] == "repeat the video":
                    frames = next(row for row in context["references"] if row["id"] == video_id)["inspect"]["frames"]
                    replacement.update(bindings=[{"asset_id": frame["asset_id"], "role": "video"} for frame in frames[:2]], prompt="Pan.")
                if task["request"] == "ambiguous video":
                    replacement.update(bindings=[{"asset_id": video_id.replace("-", "").upper(), "role": "video"}], prompt="Pan.")
                if task["request"] == "replace source":
                    Image.new("RGB", (20, 16), "blue").save(root / "replacement.png")
                    (root / "replacement.png").replace(root / "prop.png")
                del replacement["prompt"], replacement["skill_locked"]
                return "```json\n" + json.dumps({"version": 1, "segment": replacement, "suggestions": ["Hold on the desk."]}) + "\n```"

            # Even invalid single-clip settings cannot select the Director's timing or creative inputs.
            stale_options = {
                "context_length": "1",
                "requirements": "Stale Prompt Workbench input",
                "workbench": "prompt",
                "previous_prompt": "old shot",
            }

            async def director_job(
                task: str, note: str, predecessor: Optional[Dict[str, str]] = None, expected_status: int = 202, options: Any = None
            ) -> Dict[str, Any]:
                value = {
                    "node_id": "d",
                    "workflow": "director",
                    "director": {"task": task, "request": note},
                    "options": stale_options if options is None else options,
                    "prompt": {"d": {"class_type": "ArisuMiniMaxH3DirectorWorkbench", "inputs": {"film_json": json.dumps(document)}}},
                }
                if predecessor is not None:
                    value["director"]["predecessor"] = predecessor
                headers = {}
                if retry_once:
                    value.update(owner=uuid.uuid4().hex, submission_id=uuid.uuid4().hex)
                    headers = {"X-Arisu-Owner": value["owner"]}
                accepted = await client.post("/arisu/workbench/generate", json=value)
                assert accepted.status == expected_status, await accepted.text()
                if expected_status != 202:
                    return await accepted.json()
                pending = await accepted.json()
                assert pending["prompt_id"] is None
                approved = False
                for _ in range(250):
                    path = "/arisu/workbench/jobs/" + pending["id"]
                    result = await (await client.get(path, headers=headers)).json()
                    if result["state"] == "awaiting_revised_approval":
                        assert retry_once and not writes and result["backend"] == "grok"
                        review = result["review"]
                        assert review["model"] == "writer" and review["effort"] == "low"
                        choice = {"revision": review["revision"], "maximum_calls": 3}
                        assert (await client.post(path + "/approve", headers=headers, json=choice)).status == 200
                        approved = True
                    if result["state"] == "retry_available":
                        assert retry_once and approved and result["segment_index"] == 2 and not result["draft"]
                        activity_url = "/arisu/workbench/logs?job=" + pending["id"]
                        assert (await client.get(activity_url)).status == 404
                        assert (await (await client.get(activity_url, headers=headers)).json())["lines"]
                        review = result["review"]
                        choice = {"revision": review["revision"], "maximum_calls": review["calls"]["maximum"]}
                        assert (await client.post(path + "/retry", json=choice)).status == 404
                        assert (await client.post(path + "/retry", headers=headers, json=choice)).status == 200
                    if result["state"] in ("complete", "failed", "cancelled") and not owner.agents.guard.locked():
                        return result
                    await asyncio.sleep(0.04)
                raise AssertionError("Director task did not finish")

            with monkeypatch.context() as local:
                local.setattr(owner, "execute", real_execute)
                local.setattr(workbench_routes, "image_roots", lambda *args: {"input": str(root), "output": str(output)})
                local.setattr(owner.agents, "generate", generate_director)
                for options in ([], {"agent": "unknown"}):
                    assert "error" in await director_job("plan", "", expected_status=400, options=options)
                invalid_clip = await client.post(
                    "/arisu/workbench/generate", json={"node_id": "w", "workflow": "tab", "prompt": graph, "options": stale_options}
                )
                assert invalid_clip.status == 400 and "context length" in (await invalid_clip.json())["error"]
                document["film"]["director_skill"] = "custom:story"
                assert "error" in await director_job("plan", "", expected_status=400)
                document["film"]["director_skill"] = "custom:handwritten"
                plan["coverage"]["Keep the morning light"] = ["missing"]
                invalid = await director_job("plan", "")
                assert invalid["state"] == "failed" and "unknown segment in coverage" in invalid["error"] and not invalid["draft"]
                plan["coverage"]["Keep the morning light"] = ["arrival", "opening"]
                for agent, model_id, effort in (("codex", "planner", "high"), ("grok", "writer", "low")):
                    local.setitem(
                        status["agents"],
                        agent,
                        {
                            **image,
                            "ready": True,
                            "selection": {"model": "test", "effort": "medium"},
                            "models": [{"id": "test", "efforts": ["medium"]}, {"id": model_id, "efforts": [effort]}],
                        },
                    )
                roles = {
                    "agent": "codex",
                    "model": "planner",
                    "effort": "high",
                    "writer": {"agent": "grok", "model": "writer", "effort": "low"},
                }
                assert "error" in await director_job("plan", "", expected_status=400, options=roles)
                retry_once = True
                for invalid in ({"model": "missing"}, {"effort": "medium"}):
                    options = {**roles, "writer": {**roles["writer"], **invalid}}
                    assert "error" in await director_job("plan", "", expected_status=400, options=options)
                result = await director_job("plan", "", options=roles)
                retry_once = False
                assert writes == ["arrival", "opening", "opening"] and result["calls_completed"] == 3
                assert result["state"] == "complete", result["error"]
                draft = json.loads(result["draft"])
                # The same runtime target admits both this short sequence and the longer film below.
                assert [s["seconds"] for s in draft["segments"]] == [8, 6]
                assert draft["segments"][1]["prompt"] == segments[1]["prompt"].replace("<Picture 1>", "<Picture:box>")
                assert draft["segments"][1]["bindings"] == segments[1]["bindings"]
                assert draft["coverage"] == plan["coverage"] and not document["segments"]
                # The film has its own budget: twenty individually short prompts
                # can exceed 7000 characters in total without truncation or refusal.
                long_prompt = "The camera crosses the quiet room. " * 170
                plan["segments"] = [
                    {
                        **segments[i % 2],
                        "id": segments[i]["id"] if i < 2 else f"scene-{i}",
                        "prompt": h3_prompt(long_prompt, references=bool(i % 2)),
                    }
                    for i in range(20)
                ]
                long_result = await director_job("plan", "")
                assert long_result["state"] == "complete", long_result["error"]
                long_draft = json.loads(long_result["draft"])
                assert [s["seconds"] for s in long_draft["segments"]] == [8, 6] * 10
                assert [s["prompt"] for s in long_draft["segments"]] == [s["prompt"] for s in plan["segments"]]
                # UTF-8 size, not the sum of prompt character counts, bounds the JSON.
                # Each prompt remains below 7000 characters, but this film is too large.
                for segment in plan["segments"]:
                    segment["prompt"] = h3_prompt("镜头缓慢移动。" * 850, references=bool(segment["bindings"]))
                oversized = await director_job("plan", "")
                assert oversized["state"] == "failed" and "budget" in oversized["error"] and not oversized["draft"]
                assert not document["segments"]
                plan["segments"] = segments
                document["film"] = {"brief": "## Sound\n\nA bell rings throughout the film.\n"}
                document.update({key: draft[key] for key in ("segments", "outline", "continuity", "coverage")}, selected="opening")
                document["segments"][1].update(skill="custom:handwritten", skill_locked=True)
                result = await director_job("refine", "Slow the action")
                assert result["state"] == "complete", result["error"]
                assert result["director_tail_frames"] is False
                with_footage = await director_job("refine", "use the footage", receipt)
                assert with_footage["state"] == "complete" and with_footage["director_tail_frames"] is True, with_footage
                cut = await director_job("refine", "hard cut", receipt)
                assert json.loads(cut["draft"])["segment"]["transition"] == "cut"
                legacy = await director_job("refine", "use the footage", {**receipt, "revision": "0" * 64})
                assert legacy["state"] == "complete" and legacy["director_tail_frames"] is True, legacy
                for task, wrong in (
                    ("plan", receipt),
                    ("refine", {**receipt, "segment": "opening"}),
                    ("refine", {**receipt, "project": "../outside"}),
                    ("refine", {**receipt, "video": "../clip_00001_.mp4"}),
                ):
                    assert "error" in await director_job(task, "inspect" if task == "refine" else "", wrong, expected_status=400)
                replacement = json.loads(result["draft"])["segment"]
                stable_uid = document["segments"][0]["uid"]
                assert replacement["uid"] == document["segments"][1]["uid"] and replacement["uid"] != stable_uid
                assert replacement["id"] == "opening" and replacement["seconds"] == 9
                assert document["segments"][0] == {**segments[0], "uid": stable_uid}
                assert (
                    replacement["bindings"] == [{"asset_id": "box", "role": "image"}]
                    and replacement["prompt"] == "Open <Picture:box> slowly."
                )
                result = await director_job("refine", "more")
                assert result["state"] == "failed" and "budget" in result["error"] and not result["draft"]
                result = await director_job("refine", "zoom")
                assert result["state"] == "failed" and "Segment opening" in result["error"] and "asset box" in result["error"]
                assert not result["draft"] and document["segments"][1]["bindings"] == segments[1]["bindings"]
                result = await director_job("refine", "long chime")
                assert result["state"] == "failed" and "asset motion" in result["error"] and not result["draft"]
                # Even a library asset named "motion" does not own a predecessor still.
                # An alternate UUID spelling can identify two saved IDs of different kinds.
                # Selecting the only video would silently guess which source the provider meant.
                document["assets"].append({**document["assets"][1], "id": video_id.replace("-", "")})
                for refused, reason in (
                    ("unknown", "missing"),
                    ("unused", "muted"),
                    ("bind the tail", "missing"),
                    ("repeat the video", "more than once"),
                    ("ambiguous video", "ambiguous"),
                ):
                    result = await director_job("refine", refused, receipt if refused == "bind the tail" else None)
                    assert (
                        result["state"] == "failed"
                        and "Segment opening" in result["error"]
                        and reason in result["error"]
                        and not result["draft"]
                    ), result
                    if refused == "unused":
                        assert "never-opened.png" in result["error"]
                # Review still refers to the image staged before generation if it changes during the job.
                submitted = deepcopy(document)
                result = await director_job("refine", "replace source")
                assert result["state"] == "failed" and "asset box" in result["error"] and not result["draft"]
                assert document == submitted
                assert calls == ["plan"] * 4 + ["refine"] * 13 and not queued
            with monkeypatch.context() as local:
                local.setattr(owner, "execute", real_execute)
                local.setattr(workbench_routes, "image_roots", lambda *args: {"input": str(root), "output": str(output)})
                await _direct_profiles(client, owner, local, root, image)
            # Real operations still refuse concurrent generation immediately.
            owner.agents.guard.acquire()
            try:
                response = await client.post(
                    "/arisu/workbench/generate", json={"node_id": "w", "workflow": "other", "prompt": graph, "options": {}}
                )
                assert response.status == 409 and not queued
            finally:
                owner.agents.guard.release()
            # Disabled motion ignores even unsupported wired producers and never enters the queue.
            graph["w"]["inputs"].update(context_latent=["s", 0], vae=["s", 0])
            response = await client.post(
                "/arisu/workbench/generate",
                json={"node_id": "w", "workflow": "disabled", "prompt": graph, "options": {"motion_enabled": False}},
            )
            assert response.status == 202 and (await response.json())["prompt_id"] is None and not queued
            await asyncio.sleep(0.01)
            # Enabled motion submits only the allowlisted motion dependencies.
            graph["w"]["inputs"].update(context_latent=["l", 0], vae=["v", 0])
            graph["l"] = {"class_type": "MiniMaxH3MotionContextLoadLatent", "inputs": {"clip_index": ["math", 1], "latent_path": "context"}}
            graph["math"] = {"class_type": "ComfyMathExpression", "inputs": {"expression": "a - 1", "values.a": ["i", 0]}}
            graph["i"] = {"class_type": "UnknownInteger", "inputs": {"value": 2}}
            graph["v"] = {"class_type": "VAELoader", "inputs": {"vae_name": "test"}}
            registered = []
            monkeypatch.setattr(workbench_routes.workbench_execution, "vae_identity", lambda job: "test-revision")
            monkeypatch.setattr(workbench_routes.workbench_execution, "register", lambda *args: registered.append(args))
            response = await client.post(
                "/arisu/workbench/generate", json={"node_id": "w", "workflow": "motion", "prompt": graph, "options": {}}
            )
            assert response.status == 400 and "clip_index" in (await response.json())["error"]
            assert not queued and not registered and not owner.agents.guard.locked()
            graph["i"]["class_type"] = "PrimitiveInt"
            response = await client.post(
                "/arisu/workbench/generate", json={"node_id": "w", "workflow": "motion", "prompt": graph, "options": {}}
            )
            assert response.status == 202 and (await response.json())["prompt_id"]
            assert len(queued) == 1 and set(queued[0][2]) == {"w", "l", "v"}
            assert queued[0][2]["l"]["inputs"]["clip_index"] == 1
            assert registered[0][2] is queued[0][2]
            await asyncio.sleep(0.01)
            # Queue tracking cannot mistake a running video for completion of this job.
            server.prompt_queue.get_current_queue = lambda: ([queued[0]], [])
            server.prompt_queue.delete_queue_item = lambda predicate: None
            assert not registered[0][1].queue_finished()
            server.prompt_queue.get_current_queue = lambda: ([], [])
            assert registered[0][1].queue_finished()
            response = await client.post("/arisu/workbench/release", json={"workflow": "tab"})
            assert response.status == 200
            response = await client.get("/arisu/workbench/jobs/" + identifier)
            assert response.status == 404

        # Cancellation during a threaded reservation must still hand its guard to cleanup.
        entered, finish = threading.Event(), threading.Event()
        create = owner.create

        def delayed_create(*args):
            job = create(*args)
            entered.set()
            finish.wait(2)
            return job

        async def direct_body(value):
            return value

        monkeypatch.setattr(owner, "create", delayed_create)
        monkeypatch.setattr(workbench_routes, "body", direct_body)
        handler = next(route.handler for route in server.routes if route.path == "/arisu/workbench/generate")
        request = asyncio.create_task(handler({"node_id": "w", "workflow": "cancelled-tab", "prompt": graph, "options": {}}))
        assert await asyncio.to_thread(entered.wait, 2)
        request.cancel()
        await asyncio.sleep(0)
        assert owner.agents.guard.locked()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await request
        await asyncio.sleep(0.02)
        assert not owner.agents.guard.locked()
        assert any(job.workflow == "cancelled-tab" and job.cancelled.is_set() for job in owner.jobs.values())

    asyncio.run(scenario())


async def _direct_profiles(client: TestClient, owner: Workbench, patch: pytest.MonkeyPatch, root: Path, cli_info: Dict[str, Any]):
    """Exercise two saved connections through the HTTP boundary without a real provider."""
    patch.setattr(owner.agents, "status", lambda: {"docker": False, "agents": {}})
    patch.setattr(owner.agents, "require_current_image", lambda *args: pytest.fail("Docker admission on direct job"))
    base = "/arisu/workbench"
    token = uuid.uuid4().hex
    headers = {"X-Arisu-Owner": token}
    key = "synthetic-private-value"
    credentials = (key + "-first", key + "-second")
    received = []
    roles = {}
    cases = []
    stream_open = asyncio.Event()
    release_stream = asyncio.Event()
    segment = {
        "id": "s1",
        "intent": "Arrival",
        "opening": "Red box",
        "closing": "Lid opens",
        "transition": "cut",
        "overlap_frames": 0,
        "seconds": 10,
        "bindings": [{"asset_id": "box", "role": "image"}],
        "skill": "bundled:with-ref",
        "skill_reason": "Show box.",
    }
    document = {
        "version": 1,
        "film": {
            "brief": "Open the box",
            "director_skill": "custom:handwritten",
            "min_seconds": 10,
            "max_seconds": 10,
            "target_runtime": "1 min",
        },
        "assets": [{"id": "box", "kind": "image", "root": "input", "path": "prop.png", "note": "Red prop"}],
        "segments": [],
    }

    async def endpoint(request: web.Request) -> web.StreamResponse:
        streaming = request.path.startswith("/other/")
        if streaming:
            assert request.headers["X-Key"] == credentials[1] and "Authorization" not in request.headers
        else:
            assert request.headers["Authorization"] == "Bearer " + credentials[0] and "X-Key" not in request.headers
        if request.method == "GET":
            assert request.path == "/other/suggest"
            return web.json_response({"data": [{"id": "fictional-choice"}]})
        raw = await request.text()
        assert key not in raw and "prop.png" not in raw and "/inputs/" not in raw
        data = json.loads(raw)
        assert request.path == ("/other/chat" if streaming else "/team/v3/respond")
        assert data["stream"] is streaming and data["model"] == ("second" if streaming else "manual-id")
        assert ("max_completion_tokens" in data) is streaming and ("max_tokens" in data) is not streaming
        assert data["max_completion_tokens" if streaming else "max_tokens"] == 4096
        assert "tools" not in data and "temperature" not in data
        content = data["messages"][1]["content"]
        text = "A short test."
        stage = "test"
        if len(content) > 1:
            assert content[1]["image_url"]["url"].startswith("data:image/png;" if streaming else "data:image/webp;")
            packet = json.loads(content[0]["text"])
            context = packet["context"]
            assert context["assets"][0]["attachment_index"] == 1 and context["assets"][0]["note"] == "Red prop"
            assert all("file" not in row and "name" not in row and "path" not in row for row in context["assets"])
            assert "get_context" not in content[0]["text"] and "read_skill" not in content[0]["text"]
            task = context.get("director", {})
            stage = task.get("task", "prompt")
            label = task["selected"] if stage == "write" else stage
            received.append(label)
            attachment = context["assets"][0]["id"]
            if stage == "plan":
                rows = [segment] + [{**segment, "id": f"s{i}", "transition": "continuation", "overlap_frames": 22} for i in range(2, 8)]
                # The director may copy the image attachment ID alongside literal library IDs.
                rows[0] = {**segment, "bindings": [{"asset_id": attachment, "role": "image"}]}
                coverage = [{"requirement": "Open", "segment_ids": ["s1"]}] if streaming else {"Open": ["s1"]}
                text = json.dumps({"version": 1, "outline": "Arrival", "continuity": "Same box", "coverage": coverage, "segments": rows})
            elif stage == "refine":
                replacement = segment
                if streaming and not context.get("retry_feedback"):
                    replacement = {**segment, "bindings": [{"asset_id": "invented-private-id", "role": "image"}]}
                assert "invented-private-id" not in raw
                text = json.dumps({"version": 1, "segment": replacement, "suggestions": []})
            else:
                assert "response_format" not in data
                assert all("sequence-director" not in guide["document"] for guide in packet["guides"])
                action = f"Close <Picture:{attachment}>." if task.get("original_prompt") else "Hold on the box. 雨"
                text = "```markdown\n" + h3_prompt(action) + "\n```"
                if label == "s4" and received.count("s4") == 1:
                    text = "```text\n" + h3_prompt("An invented <Picture:missing>.") + "\n```"
                elif label == "s4":
                    assert context["retry_feedback"] and "missing" not in context["retry_feedback"]
            if stage in ("plan", "refine"):
                assert data["response_format"]["type"] == ("json_schema" if streaming else "json_object")
                schema = json.loads(data["messages"][0]["content"].splitlines()[-1])
                if streaming:
                    assert data["response_format"]["json_schema"] == {"name": stage, "strict": True, "schema": schema}
                if stage == "plan":
                    assert schema["properties"]["coverage"]["type"] == ("array" if streaming else "object")
        mode = cases.pop(0) if cases else ""
        if content[0]["type"] == "input_audio":
            received.append("audio")
            [block] = content
            assert block["input_audio"]["format"] == "wav" and "reasoning_effort" not in data
            assert data["response_format"]["type"] == ("json_schema" if streaming else "json_object")
            with wave.open(BytesIO(base64.b64decode(block["input_audio"]["data"], validate=True))) as wav:
                assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()) == (1, 2, 16000, 16000)
                assert wav.readframes(16000) == bytes(32000)
            if mode != "bad-audio":
                text = json.dumps(
                    {"status": "unusable", "reason": "no_speech", "voice_profile": None, "speaking_style": None, "observed_delivery": None}
                )
        elif stage in roles:
            assert (data["model"], data["reasoning_effort"]) == roles[stage]
        elif streaming:
            assert data["reasoning_effort"] == "low"
        else:
            assert "reasoning_effort" not in data
        if mode == "redirect":
            raise web.HTTPFound("https://forbidden.example.org")
        if mode.isdigit():
            return web.Response(status=int(mode), text=key)
        if mode == "bad-utf8":
            return web.Response(body=b'{"choices":"\xff"}')
        if mode == "invalid":
            return web.Response(body=b'{"choices":[],"choices":[]}')
        # Missing [DONE] must fail even if a test request already received a length event.
        reasoning_only = mode == "reasoning-only" or (mode == "interrupted" and len(content) == 1)
        finish = "length" if reasoning_only or mode == "truncated" else "stop"
        usage = {"prompt_tokens": 100, "completion_tokens": 4096 if reasoning_only else 10}

        def answer(reason: Optional[str], body: Dict[str, Any]) -> Dict[str, Any]:
            choice = {"index": 0, "finish_reason": reason, "delta" if streaming else "message": body}
            return {"choices": [choice], "usage": None if streaming and finish == "length" else usage}

        image_echo = " data:image/png;base64,ZmFrZQ=="
        if not streaming:
            thought = "private-reasoning 雪 " + credentials[0] + image_echo
            packet = answer(finish, {"role": "assistant", "content": None if reasoning_only else text, "reasoning_content": thought})
            if mode == "tool":
                packet["choices"][0]["message"]["tool_calls"] = [{"id": "bad"}]
            if mode == "too-large":
                # Valid JSON so only the byte limit can reject it.
                return web.Response(body=json.dumps(packet).encode().ljust(2 * 1024 * 1024 + 1))
            if mode == "slow":
                # A non-streaming call still has to finish within the profile timeout.
                response = web.StreamResponse()
                await response.prepare(request)
                await response.write(json.dumps(packet).encode())
                for _ in range(4):
                    await response.write(b" ")
                    await asyncio.sleep(0.3)
                return response
            return web.json_response(packet)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        if mode == "keepalives":
            # The connection stays live past the test timeout before the first model output.
            for _ in range(4):
                await response.write(b": keepalive\n\n")
                await asyncio.sleep(0.3)
        if stage == "plan":
            # Repeated event metadata alone can exceed 2 MiB before the outline arrives.
            delta = {"object": "chat.completion.chunk", "model": data["model"], **answer(None, {"reasoning_content": "…"})}
            frame = ("data: " + json.dumps(delta) + "\n\n").encode()
            await response.write(frame * (2 * 1024 * 1024 // len(frame) + 1))
        if mode == "oversized-stream":
            # Even ignored SSE comments count toward the transfer limit.
            comment = b":" + b" " * (64 * 1024 - 3) + b"\n\n"
            for _ in range(1024):
                await response.write(comment)
        elif mode == "oversized-event":
            thought = answer(None, {"reasoning_content": "x" * (512 * 1024)})
            await response.write(("data: " + json.dumps(thought) + "\n\n").encode())
        elif mode == "oversized-answer":
            frame = ("data: " + json.dumps(answer(None, {"content": "x" * (256 * 1024)})) + "\n\n").encode()
            await response.write(frame * 2)
        if reasoning_only:
            text = ""
        chunks = (
            answer(None, {"role": "assistant", "reasoning_content": "private-", "content": None}),
            answer(None, {"reasoning_content": "reasoning 雪 " + key, "content": text[:6]}),
            answer(None, {"reasoning_content": credentials[1][len(key) :] + image_echo}),
            answer(None, {"content": text[6:]}),
            answer(finish, {}),
        )
        if finish == "length":
            chunks += ({"choices": [], "usage": usage},)
        for index, chunk in enumerate(chunks):
            if mode == "slow" and index:
                # Four short gaps exceed the one-second profile timeout in total.
                await asyncio.sleep(0.3)
            data = ("data: " + json.dumps(chunk, ensure_ascii=False) + "\r\n\r\n").encode()
            await response.write(data[:23])
            await response.write(data[23:])
            if mode in ("hold", "idle") and index == 1:
                stream_open.set()
                await release_stream.wait()
                return response
        if mode != "interrupted":
            await response.write(b"data: [DONE]\n\n")
        return response

    service = web.Application()
    service.router.add_route("*", "/{path:.*}", endpoint)
    async with TestServer(service) as fixture:
        original = aiohttp.ClientSession.request

        def route(session: Any, method: str, url: Any, **kwargs: Any) -> Any:
            # Replace only the final network hop. Both real protocol parsers consume socket responses.
            if isinstance(url, str) and url.startswith("https://"):
                assert kwargs["allow_redirects"] is False
                path = url.split(".example.org", 1)[1]
                assert url == ("https://two.example.org" if path.startswith("/other/") else "https://one.example.org") + path
                url = fixture.make_url(path)
            return original(session, method, url, **kwargs)

        patch.setattr(aiohttp.ClientSession, "request", route)

        async def post(path: str, value: Dict[str, Any], status: int = 200) -> Dict[str, Any]:
            response = await client.post(base + path, json=value, headers=headers)
            assert response.status == status, (path, await response.text())
            assert key not in await response.text()
            return await response.json()

        async def poll(path: str, expected: str) -> Dict[str, Any]:
            for _ in range(500):
                response = await client.get(base + path, headers=headers)
                state = await response.json()
                assert key not in str(state) and "private-reasoning" not in str(state)
                if state["state"] == expected:
                    if expected in ("complete", "cancelled", "failed") and owner.agents.guard.locked():
                        await asyncio.sleep(0.01)
                        continue
                    return state
                if state["state"] == "retry_available":
                    # Release an unexpected review before failing so teardown does not wait five minutes.
                    await post("/release", {"id": state["id"]})
                assert state["state"] in ("preparing", "generating", "cancelling"), state
                await asyncio.sleep(0.01)
            raise AssertionError(state)

        async def activity(path: str) -> Dict[str, Dict[str, str]]:
            response = await client.get(base + "/logs", params={"job": path.split("/")[-1]}, headers=headers)
            assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
            page = await response.json()
            assert key not in str(page) and "ZmFrZQ" not in str(page)
            records: Dict[str, Dict[str, str]] = {"analysis": {}, "agent": {}}
            for line in page["lines"]:
                if line.startswith("ARISU_ACTIVITY "):
                    for entry in json.loads(line.removeprefix("ARISU_ACTIVITY "))["entries"]:
                        items = records[entry["kind"]]
                        identifier = entry["id"]
                        assert identifier
                        if entry.get("append"):
                            items[identifier] += entry["text"]
                        else:
                            items[identifier] = entry["text"]
            return records

        async def approve(path: str, state: Dict[str, Any], action: str = "approve"):
            review = state["review"]
            assert not state["draft"] and review["documents"] and review["images"]
            value = {"revision": review["revision"], "maximum_calls": review["calls"]["maximum"]}
            response = await client.post(base + path + "/" + action, json=value)
            assert response.status == 404
            responses = await asyncio.gather(*(client.post(base + path + "/" + action, json=value, headers=headers) for _ in range(2)))
            assert sorted(r.status for r in responses) == [200, 409]

        def binding(profile: Dict[str, Any]) -> Dict[str, Any]:
            return {"agent": "api", "selection_id": profile["id"], "revision": profile["revision"]}

        async def start(profile: Optional[Dict[str, Any]], kind: str = "prompt", **overrides: Any) -> str:
            opts = binding(profile) if profile else {"agent": "codex"}
            opts.update(overrides)
            value = {"workflow": "direct", "node_id": "w", "options": opts, "submission_id": uuid.uuid4().hex, "owner": token}
            if kind == "prompt":
                resources = {
                    "version": 1,
                    "keyframes": {"first": None, "last": None},
                    "references": [{"kind": "image", "id": "box", "root": "input", "path": "prop.png", "muted": False}],
                }
                value["prompt"] = {
                    "w": {"class_type": "ArisuMiniMaxH3PromptWorkbench", "inputs": {"resources": ["r", 0], "finalized_prompt": "keep"}},
                    "r": {
                        "class_type": "ArisuMiniMaxH3ResourceStudio",
                        "inputs": {"aspect_ratio": "16:9 (Widescreen)", "resources_json": json.dumps(resources)},
                    },
                }
                opts.update(source_id="studio", reference_notes={"studio:box:input:prop.png": "Red prop"})
            else:
                value["director"] = {"task": kind, "request": "" if kind == "plan" else "Close it."}
                value["prompt"] = {"w": {"class_type": "ArisuMiniMaxH3DirectorWorkbench", "inputs": {"film_json": json.dumps(document)}}}
            await post("/generate", {**value, "options": {**opts, "base_url": "https://forbidden.example.org"}}, 400)
            if profile is None:
                await post("/generate", {k: v for k, v in value.items() if k not in ("owner", "submission_id")}, 400)
                for bad, status in (
                    ({"base_url": "https://forbidden.example.org"}, 400),
                    ({"effort": "off"}, 400),
                    ({"revision": "old"}, 409),
                ):
                    writer = {**opts["writer"], **bad}
                    await post("/generate", {**value, "options": {**opts, "writer": writer}}, status)
            pending = await post("/generate", value, 202)
            assert await post("/generate", value, 202) == pending
            path = "/jobs/" + pending["id"]
            assert (await client.get(base + path)).status == 404
            return path

        assert not (await (await client.get(base + "/status")).json())["profiles"]
        ambiguous = await client.post(
            base + "/profiles", data=b'{"secret":"first","secret":"second"}', headers={"Content-Type": "application/json"}
        )
        assert ambiguous.status == 400 and "secret" not in await ambiguous.text()
        created = []
        for stream in (False, True):
            profile = {
                "label": "Studio",
                "model": "second" if stream else "manual-id",
                "base_url": "https://two.example.org/other/" if stream else "https://one.example.org/team/v3",
                "chat_path": "chat" if stream else "respond",
                "models_path": "suggest" if stream else None,
                "auth": {"mode": "header", "header": "X-Key"} if stream else {"mode": "bearer"},
                "capabilities": {
                    "vision": True,
                    "max_images": 2 if stream else 10,
                    "image_types": ["image/png" if stream else "image/webp"],
                    "max_request_bytes": 1048576,
                    "context_tokens": 64000,
                    "max_output_tokens": 8192,
                },
                "generation": {
                    "max_tokens_field": "max_completion_tokens" if stream else "max_tokens",
                    "output_tokens": 4096,
                    "stream": stream,
                    "structured_output": "json_schema" if stream else "json_object",
                    "timeout_seconds": 1,
                },
            }
            # Run a confirmed audio test through the same authenticated JSON and streaming transports.
            audio = {k: v for k, v in profile.items() if k != "models_path"}
            audio.update(protocol="audio_chat", capabilities={"max_request_bytes": 1048576})
            create = {"action": "create", "kind": "audio", "profile": audio, "secret": credentials[int(stream)]}
            row = (await post("/profiles", create))["profile"]
            ref = {"id": row["id"], "revision": row["revision"]}
            test = {"agent": "audio", "action": "test", **ref}
            await post("/action", test, 400)
            test["confirm"] = True
            for extra in ({"options": {}}, {"sources": []}, {"base_url": "https://elsewhere.example.org"}, {"action": "models"}):
                await post("/action", {**test, **extra}, 400)
            await post("/action", {**test, "revision": "stale"}, 409)
            with owner.agents.guard:
                await post("/action", test, 409)
            assert not received
            prior_logs = owner.agents.read_logs()
            result = await post("/action", test)
            assert result == {"success": True, "usage": {"prompt_tokens": 100, "completion_tokens": 10}}
            failures = ["bad-audio", "truncated"]
            if stream:
                failures.append("keepalives")
            for mode in failures:
                cases.append(mode)
                failure = await post("/action", test, 400)
                assert "private-reasoning" not in str(failure) and "A short test." not in str(failure)
            assert owner.agents.read_logs() == prior_logs
            assert received == ["audio"] * (1 + len(failures))
            received.clear()
            edit = {"kind": "audio", "action": "edit", **ref}
            if stream:
                # Dropping the settings request must free the worker before the provider timeout.
                long_wait = {**audio, "generation": {**audio["generation"], "timeout_seconds": 30}}
                row = (await post("/profiles", {**edit, "profile": long_wait}))["profile"]
                edit["revision"] = row["revision"]
                cases.append("hold")
                pending = asyncio.create_task(post("/action", {**test, "revision": row["revision"]}))
                try:
                    await asyncio.wait_for(stream_open.wait(), 5)
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                    for _ in range(100):
                        if not owner.agents.guard.locked():
                            break
                        await asyncio.sleep(0.02)
                    assert not owner.agents.guard.locked()
                finally:
                    release_stream.set()
                    stream_open.clear()
                assert received == ["audio"]
                received.clear()
            small = {**audio, "capabilities": {"max_request_bytes": 32768}}
            row = (await post("/profiles", {**edit, "profile": small}))["profile"]
            ref["revision"] = row["revision"]
            failure = await post("/action", {**test, **ref}, 400)
            assert "32768" in failure["error"] and not received
            await post("/profiles", {"kind": "audio", "action": "delete", **ref, "confirm": True})

            if stream:
                profile["generation"]["reasoning_effort"] = "low"
                profile["pricing"] = {"currency": "USD", "input_per_million": "1.00", "output_per_million": "3.00"}
            else:
                manual = profile
            for bad in (
                {"generation": {**profile["generation"], "reasoning_effort": "unknown"}},
                {"chat_path": "../escape"},
                {"base_url": "https://127.0.0.1"},
                {"base_url": "https://name@one.example.org"},
                {"auth": {"mode": "header", "header": "Host"}},
                {"auth": {"mode": "bearer", "credential_ref": "fake"}},
            ):
                await post("/profiles", {"action": "create", "kind": "api", "profile": {**profile, **bad}}, 400)
            saved = (await post("/profiles", {"action": "create", "kind": "api", "profile": profile, "secret": credentials[int(stream)]}))[
                "profile"
            ]
            created.append(saved)
            assert saved["auth"]["configured"] and "credential_ref" not in str(saved)
            assert key not in (owner.directory / CONFIG_NAME).read_text()
            ref = {"id": saved["id"], "revision": saved["revision"]}
            action = {"agent": "api", **ref}
            if stream:
                assert (await post("/action", {**action, "action": "models"}))["models"] == ["fictional-choice"]
            else:
                await post("/action", {**action, "action": "models"}, 400)
            await post("/action", {**action, "action": "test"}, 400)
            test = {**action, "action": "test", "confirm": True}
            if stream:
                cases.append("keepalives")
                await post("/action", test, 400)
                cases.append("slow")
            result = await post("/action", test)
            assert result["success"] and not result.get("truncated")
            for mode in ("reasoning-only", "truncated"):
                cases.append(mode)
                result = await post("/action", test)
                assert result["success"] and result["truncated"]
                assert result["usage"]["completion_tokens"] == (4096 if mode == "reasoning-only" else 10)
                assert "private-reasoning" not in str(result) and "A short test." not in str(result)
            for mode in ("interrupted", "oversized-stream", "oversized-event", "oversized-answer") if stream else ("tool", "slow"):
                cases.append(mode)
                await post("/action", test, 400)
            assert not received
            path = await start(saved)
            state = await poll(path, "awaiting_approval")
            review = state["review"]
            assert state["calls_started"] == 0
            await post(path + "/approve", {"revision": review["revision"], "maximum_calls": 2}, 400)
            assert saved["destination"] == review["destination"] and bool(review["estimate"]) == stream
            preview = base + path + "/preview/" + review["images"][0]["id"]
            assert (await client.get(preview)).status == 404
            assert (await client.get(preview, headers={**headers, "Origin": "https://unrelated.example.org"})).status == 403
            image = await client.get(preview, headers=headers)
            assert image.status == 200 and image.headers["Cache-Control"] == "no-store"
            await post(path + "/approve", {"revision": "stale", "maximum_calls": 1}, 409)
            assert not received
            if stream:
                cases.append("slow")
            await approve(path, state)
            result = await poll(path, "complete")
            assert result["draft"] == h3_prompt("Hold on the box. 雨") and received == ["prompt"]
            records = await activity(path)
            assert len(records["analysis"]) == 1 and "private-reasoning 雪" in next(iter(records["analysis"].values()))
            assert list(records["agent"].values()) == ["```markdown\n" + h3_prompt("Hold on the box. 雨") + "\n```"]
            # Polling shared settings or knowing the job ID must not expose an API transcript.
            assert not (await (await client.get(base + "/logs")).json())["lines"]
            for unauthorized in ({}, {"X-Arisu-Owner": uuid.uuid4().hex}):
                assert (await client.get(base + "/logs", params={"job": result["id"]}, headers=unauthorized)).status == 404
            assert (
                await client.get(base + "/logs", params={"job": result["id"]}, headers={**headers, "Origin": "https://foreign.invalid"})
            ).status == 403
            assert (await client.get(preview, headers=headers)).status == 404
            assert result["usage"]["prompt_tokens"] == 100 and ("cost" in result["usage"]) == stream

            path = await start(saved, "plan")
            planning = await poll(path, "awaiting_approval")
            assert planning["review"]["calls"]["expected"] == 8
            assert set(planning["review"]["documents"]) == {"custom:handwritten / SKILL.md", "custom:handwritten / arc.md"}
            await approve(path, planning)
            writers = await poll(path, "awaiting_revised_approval")
            assert all(doc.startswith("bundled:with-ref / ") for doc in writers["review"]["documents"])
            assert writers["review"]["calls"]["maximum"] == 8 and writers["calls_started"] == 1
            await approve(path, writers)
            retry = await poll(path, "retry_available")
            assert (retry["segment_index"], retry["calls_started"], retry["calls_completed"]) == (4, 5, 4)
            assert retry["review"]["calls"]["maximum"] == 9
            await approve(path, retry, "retry")
            result = await poll(path, "complete")
            assert result["calls_started"] == 9 and result["calls_completed"] == 8
            records = await activity(path)
            assert len(records["analysis"]) == len(records["agent"]) == 9
            assert received == ["prompt", "plan", "s1", "s2", "s3", "s4", "s4", "s5", "s6", "s7"]
            draft = json.loads(result["draft"])
            assert len(draft["segments"]) == 7 and draft["coverage"] == {"Open": ["s1"]}
            assert draft["segments"][0]["bindings"] == segment["bindings"]
            document.update(segments=draft["segments"], selected="s1")
            # The same model can use a writer override or retain its own default effort.
            roles["refine"] = (saved["model"], "max")
            if stream:
                roles["write"] = (saved["model"], "high")
                path = await start(saved, "refine", effort="max", writer={"effort": "high"})
            else:
                path = await start(saved, "refine", effort="max")
            await approve(path, await poll(path, "awaiting_approval"))
            if stream:
                retry = await poll(path, "retry_available")
                assert not retry["draft"] and "invented-private-id" not in retry["review"]["reason"]
                await approve(path, retry, "retry")
            await approve(path, await poll(path, "awaiting_revised_approval"))
            result = await poll(path, "complete")
            assert json.loads(result["draft"])["segment"]["prompt"] == h3_prompt("Close <Picture:box>.")
            assert received[-2:] == ["refine", "s1"]
            roles.clear()
            document.update(segments=[], selected="")
            received.clear()

            for mode in (
                ("truncated", "interrupted", "hold", "idle")
                if stream
                else ("truncated", "invalid", "bad-utf8", "too-large", "redirect", "401", "403", "413", "429", "503", "tool")
            ):
                cases.append(mode)
                release_stream.clear()
                path = await start(saved)
                await approve(path, await poll(path, "awaiting_approval"))
                try:
                    if mode == "hold":
                        await asyncio.wait_for(stream_open.wait(), 5)
                        for _ in range(100):
                            records = await activity(path)
                            if records["agent"]:
                                break
                            await asyncio.sleep(0.02)
                        assert list(records["analysis"].values()) == ["private-reasoning 雪 "]
                        assert list(records["agent"].values()) == ["```mar"]
                        assert not (await (await client.get(base + path, headers=headers)).json())["draft"]
                    else:
                        retry = await poll(path, "retry_available")
                        assert retry["uncertain"] and not retry["draft"] and retry["calls_started"] == 1
                        if mode.isdigit():
                            assert mode in retry["review"]["reason"]
                        if mode in ("truncated", "interrupted"):
                            assert retry["usage"]["completion_tokens"] == 10
                finally:
                    await post("/release", {"id": path.rsplit("/", 1)[1]})
                    if mode in ("hold", "idle"):
                        release_stream.set()
                assert not (await poll(path, "cancelled"))["draft"]
            if stream:
                # Incoming data cannot extend the overall generation deadline.
                with patch.context() as short:
                    short.setattr(owner, "generation_timeout", 0.7)
                    cases.append("slow")
                    path = await start(saved)
                    await approve(path, await poll(path, "awaiting_approval"))
                    failed = await poll(path, "failed")
                    assert not failed["draft"] and failed["calls_completed"] == 0
            received.clear()

        # Bill each interaction using its own profile, including the rejected writer answer.
        first = created[0]
        pricing = {"currency": "USD", "input_per_million": "4", "output_per_million": "10"}
        edit = {
            "kind": "api",
            "action": "edit",
            "id": first["id"],
            "revision": first["revision"],
            "profile": {**manual, "pricing": pricing},
        }
        first = created[0] = (await post("/profiles", edit))["profile"]
        stored = (owner.directory / CONFIG_NAME).read_bytes()
        roles.update(plan=("manual-id", "max"), write=("second", "high"))
        path = await start(first, "plan", effort="max", writer={**binding(saved), "effort": "high"})
        planning = await poll(path, "awaiting_approval")
        assert planning["review"]["calls"]["maximum"] == 1 and planning["review"]["destination"] == first["destination"]
        await approve(path, planning)
        writers = await poll(path, "awaiting_revised_approval")
        assert received == ["plan"] and writers["review"]["destination"] == saved["destination"]
        assert writers["review"]["max_images"] == 2 and writers["review"]["effort"] == "high"
        await approve(path, writers)
        retry = await poll(path, "retry_available")
        assert retry["review"]["model"] == saved["model"] and retry["review"]["effort"] == "high"
        await approve(path, retry, "retry")
        result = await poll(path, "complete")
        assert received == ["plan", "s1", "s2", "s3", "s4", "s4", "s5", "s6", "s7"]
        assert Decimal(result["usage"]["cost"]) == Decimal("0.00154")
        assert (owner.directory / CONFIG_NAME).read_bytes() == stored
        document.update(segments=json.loads(result["draft"])["segments"], selected="s1")
        roles.clear()
        received.clear()

        # A writer may receive new predecessor text, but never new instructions on an old approval.
        with patch.context() as changed:
            package = root / "package"
            parts = shutil.copytree(ASSETS / "instructions", package / "instructions")
            changed.setattr(agent_instructions, "ASSETS", package)
            path = await start(first, "refine")
            await approve(path, await poll(path, "awaiting_approval"))
            proposal = await poll(path, "awaiting_revised_approval")
            (parts / "write.txt").write_text("Changed after the preview.")
            await approve(path, proposal)
            failed = await poll(path, "failed")
            assert not failed["draft"] and received == ["refine"]
            received.clear()

        # A change of destination needs writer approval in both directions.
        def cli(_agent: str, directory: Path, *_args: Any) -> str:
            task = json.loads((directory / "context.json").read_text())["director"]["task"]
            if task == "refine":
                return "```json\n" + json.dumps({"version": 1, "segment": segment, "suggestions": []}) + "\n```"
            assert task == "write"
            return "```text\n" + h3_prompt("Close <Picture:box>.") + "\n```"

        with patch.context() as mixed:
            provider = {**cli_info, "ready": True, "selection": {"model": "test", "effort": "low"}}
            mixed.setattr(owner.agents, "status", lambda: {"docker": True, "agents": {"codex": provider}})
            mixed.setattr(owner.agents, "require_current_image", lambda _agent: cli_info["image_id"])
            mixed.setattr(owner.agents, "generate", cli)
            for director, writer in ((None, binding(saved)), (first, {"agent": "codex"})):
                path = await start(director, "refine", writer=writer)
                if director:
                    await approve(path, await poll(path, "awaiting_approval"))
                writers = await poll(path, "awaiting_revised_approval")
                assert writers["backend"] == writer["agent"] and writers["calls_started"] == 1
                assert received == (["refine"] if director else [])
                await approve(path, writers)
                result = await poll(path, "complete")
                assert json.loads(result["draft"])["segment"]["prompt"] == h3_prompt("Close <Picture:box>.")
                assert received == (["refine"] if director else ["s1"])
                received.clear()

        with patch.context() as voices:
            await _voice_jobs(owner, voices, root, token, client, post, poll, cli_info)

        # Review expiry and a replaced file both block an unused approval and thumbnail.
        path = await start(saved)
        state = await poll(path, "awaiting_approval")
        review = owner.get(state["id"]).generation
        with review.lock:
            review.expires = 0
            review.lock.notify_all()
        # The worker observes expiry asynchronously, just like the real five-minute timeout.
        assert await asyncio.to_thread(owner.agents.guard.acquire, timeout=5)
        owner.agents.guard.release()
        expired = await poll(path, "failed")
        assert not expired["draft"] and expired["calls_started"] == 0
        path = await start(saved)
        state = await poll(path, "awaiting_approval")
        Image.new("RGB", (21, 17), "orange").save(root / "prop.png")
        preview = base + path + "/preview/" + state["review"]["images"][0]["id"]
        assert (await client.get(preview, headers=headers)).status == 404
        await post(path + "/approve", {"revision": state["review"]["revision"], "maximum_calls": 1}, 409)
        await post("/release", {"id": state["id"]})
        await poll(path, "cancelled")
        assert not received

        # Rebinding cannot move an existing key or consume a stale approval.
        change = {"kind": "api", **ref}
        duplicate = (await post("/profiles", {**change, "action": "duplicate"}))["profile"]
        assert duplicate["id"] != saved["id"] and not duplicate["auth"]["configured"]
        path = await start(saved)
        state = await poll(path, "awaiting_approval")
        rebound = (
            await post("/profiles", {**change, "action": "edit", "profile": {**profile, "base_url": "https://elsewhere.example.org"}})
        )["profile"]
        assert not rebound["ready"] and not rebound["auth"]["configured"]
        await post(path + "/approve", {"revision": state["review"]["revision"], "maximum_calls": 1}, 409)
        await post("/release", {"id": state["id"]})
        await poll(path, "cancelled")
        await post("/profiles", {**change, "action": "delete", "confirm": True}, 409)
        assert not received
        for row in (created[0], duplicate, rebound):
            await post("/profiles", {"kind": "api", "action": "delete", "id": row["id"], "revision": row["revision"], "confirm": True})
        assert not list(owner.directory.glob(".workbench-key-*"))
        assert "grok" in read_configuration(owner.directory)["workbench"] and not owner.profiles.public({"models": []})


async def _voice_jobs(
    owner: Workbench, patch: pytest.MonkeyPatch, root: Path, token: str, client: TestClient, post: Any, poll: Any, cli_info: Dict[str, Any]
):
    """Analyze independently, then compare saved results in actual direct and MCP deliveries."""
    providers = ("api", "native", "codex", "grok")
    generation = {
        "output_tokens": 2048,
        "max_tokens_field": "max_tokens",
        "stream": False,
        "structured_output": "json_object",
        "timeout_seconds": 10,
    }
    remote = {
        "label": "Text",
        "base_url": "https://test.example.org",
        "chat_path": "chat",
        "auth": {"mode": "none"},
        "generation": generation,
        "model": "api",
        "capabilities": {"max_request_bytes": 1048576},
    }
    limits = {
        **remote["capabilities"],
        "vision": False,
        "context_tokens": 64000,
        "max_output_tokens": 4096,
        "max_images": 0,
        "image_types": [],
    }
    profiles = []

    def save(kind: str, data: Dict[str, Any]) -> Dict[str, Any]:
        row = owner.profiles.change({"kind": kind, "action": "create", "profile": data})["profile"]
        profiles.append(row)
        return {"agent": kind, "selection_id": row["id"], "revision": row["revision"]}

    def local(identifier: str, options: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": identifier,
            "revision": "installed",
            "options": options,
            "model": identifier,
            "capabilities": limits,
            "generation": {**generation, "structured_output": "fenced_json"},
        }

    uploads, calls = [], []
    rejected = []
    whisper = {"requirement": "Whisper the warning", "segment_ids": ["shot1", "shot3"]}

    def respond(provider: str, context: Dict[str, Any]) -> str:
        direction = context.get("director", {})
        stage = direction.get("task", "prompt")
        calls.append((provider, stage, context))
        if rejected and stage in ("prompt", "write"):
            rejected.pop()
            return "invalid draft"
        if stage == "plan":
            result = {"version": 1, "segments": segments, "outline": "A warning", "continuity": "Night", "coverage": {"Warn": ["shot0"]}}
        elif stage == "refine":
            result = {"version": 1, "segment": segments[1], "suggestions": []}
        elif stage == "revise":
            result = {
                "version": 1,
                "global_rules": "Quiet delivery",
                "preserve": "Exact words",
                "continuity": "Night",
                "coverage": [whisper],
                "boundaries": "Keep the cuts",
                "conflicts": [],
                "segments": [{"id": key, "instruction": "Whisper"} for key in whisper["segment_ids"]],
                "suggestions": [],
            }
        elif stage == "review":
            check = {**whisper, "status": "pass", "detail": "The warning is whispered."}
            if not context.get("retry_feedback"):
                check["segment_ids"] = ["shot1"]  # A partial check cannot authorize the draft.
            result = {"version": 1, "checks": [check], "corrections": [], "suggestions": []}
        else:
            return "```text\n" + h3_prompt("Whisper: 快跑！" if "revision_plan" in direction else "快跑！") + "\n```"
        raw = json.dumps(result)
        return "```json\n" + raw + "\n```" if provider != "api" else raw

    def cli(provider: str, directory: Path, *_args: Any) -> str:
        payload = importlib.import_module("mcp_server").call("get_context", {}, directory)
        context = json.loads(payload["content"][0]["text"])
        assert {p.name for p in directory.iterdir()} == {"context.json", *(asset["id"] + ".webp" for asset in context["assets"])}
        return respond(provider, context)

    async def exchange(profile: Dict[str, Any], _key: str, body: bytes, *_args: Any, **_kw: Any) -> GenerationResult:
        data = json.loads(body)
        [block] = data["messages"][1]["content"]
        if profile.get("protocol") == "audio_chat":
            assert block["type"] == "input_audio"
            uploads.append(block["input_audio"]["data"])
            if len(uploads) == 1:
                raise agent_api.InvalidResponse("Temporary failure")
            if len(uploads) == 2:
                return GenerationResult('{"private-field":1,"private-field":2}')
            if len(uploads) == 3:
                return GenerationResult('{"private-field":"unreviewed"}')
            reply = {
                "status": "ok",
                "reason": None,
                "voice_profile": traits,
                "speaking_style": style,
                "observed_delivery": {"pace": "slow", "tone": "calm", "emotion": "relief", "intensity": None},
            }
            return GenerationResult(json.dumps(reply), {"prompt_tokens": 7, "completion_tokens": 11})
        return GenerationResult(respond("api", json.loads(block["text"])["context"]))

    def native(_server: Any, _job: Any, _selection: Any, request: Any, _deadline: float) -> str:
        return respond("native", json.loads(request.text)["context"])

    audio = save("audio", {**remote, "protocol": "audio_chat", "model": "voice", "pricing": {"currency": "EUR", "per_minute": "1.5"}})
    audio.pop("agent")
    audio["mode"] = "voice_profile"
    make_audio(root / "voice.wav")
    make_av(root / "soundtrack.mkv")
    note = "这是女主角的声音"
    traits = {"pitch": "high", "timbre": "warm", "texture": "soft", "resonance": None}
    style = {
        "vocal_character": "poised",
        "articulation": "precise",
        "prosody": None,
        "language": "Mandarin Chinese",
        "dialect": None,
        "accent": "Sichuan accent",
    }
    assets = [
        {
            "id": key,
            "kind": "audio",
            "root": "input",
            "path": "voice.wav",
            "muted": False,
            "clip": {"start": start, "end": 0.9},
            "note": text,
        }
        for key, start, text in (("a", 0.1, note), ("b", 0.4, "Narrator"))
    ]
    segments = [
        {
            "id": f"shot{i}",
            "intent": "Run",
            "opening": "Wait",
            "closing": "Escape",
            "transition": "cut",
            "overlap_frames": 0,
            "seconds": 10,
            "bindings": [{"asset_id": key, "role": "audio"}],
            "skill": "bundled:with-ref",
            "skill_reason": "Voice",
        }
        for i, key in enumerate("baaa")
    ]
    film = {"version": 1, "film": {"brief": "Warn"}, "assets": assets, "segments": []}
    sources = [{k: v for k, v in asset.items() if k != "muted"} for asset in assets]
    copies = [sources[0], {**sources[0], "id": "copy", "note": ""}]

    async def start(
        director: str,
        writer: str = "",
        task: str = "prompt",
        *,
        analysis: Dict[str, Any],
        mixed: bool = False,
        workflow: str = "voices",
    ) -> str:
        options = {**roles[director], "audio_analysis": analysis}
        value = {"workflow": workflow, "node_id": "w", "owner": token, "submission_id": uuid.uuid4().hex, "options": options}
        if task == "prompt":
            source = {k: v for k, v in assets[0].items() if k != "note"}
            refs = [source, {**source, "id": "copy"}, {**source, "id": "silent", "muted": True, "path": "absent.wav"}]
            if mixed:
                refs[1] = {**source, "kind": "video", "path": "soundtrack.mkv", "id": "movie", "include_audio": True}
            options.update(source_id="studio", reference_notes={"studio:a:input:voice.wav": note})
            resources = {"version": 1, "keyframes": {"first": None, "last": None}, "references": refs}
            value["prompt"] = {
                "w": {"class_type": "ArisuMiniMaxH3PromptWorkbench", "inputs": {"resources": ["r", 0]}},
                "r": {
                    "class_type": "ArisuMiniMaxH3ResourceStudio",
                    "inputs": {"aspect_ratio": "16:9 (Widescreen)", "resources_json": json.dumps(resources)},
                },
            }
            if director == "codex":
                await post("/generate", {k: v for k, v in value.items() if k != "owner"}, 400)
                await post("/generate", {**value, "options": {**options, "audio_analysis": {**audio, "mode": "transcribe"}}}, 400)
            if director == "api" and analysis["saved"]:
                first = analysis["saved"][0]
                for invalid in (
                    {"reanalyze": True},
                    {"saved": [first, first]},
                    {"saved": [{k: v for k, v in first.items() if k != "speaking_style"}]},
                    {"saved": [{**first, "voice_profile": {**traits, "pitch": "<Audio 1>"}}]},
                    {"saved": [{**first, "speaking_style": {**style, "tone": "calm"}}]},
                    {"saved": [{**first, "revision": "other"}]},
                ):
                    bad = {**options, "audio_analysis": {**analysis, **invalid}}
                    await post("/generate", {**value, "options": bad}, 400)
        else:
            if writer != director:
                options["writer"] = roles[writer]
            elif task == "refine":
                options["writer"] = second.get(writer, {**roles[writer], "model": writer + "-second"})
            value["prompt"] = {"w": {"class_type": "ArisuMiniMaxH3DirectorWorkbench", "inputs": {"film_json": json.dumps(film)}}}
            value["director"] = {"task": task, "request": "Shout" if task == "refine" else ""}
            if task == "revise":
                value["director"].update(request=whisper["requirement"], targets=["shot3", "shot1"], mode="prompts", check=True)
        if director == "codex":
            for invalid in (audio, {**audio, **analysis}, {**analysis, "reanalyze": True}):
                await post("/generate", {**value, "options": {**options, "audio_analysis": invalid}}, 400)
        pending = await post("/generate", value, 202)
        assert await post("/generate", value, 202) == pending
        return "/jobs/" + pending["id"]

    async def authorize(path: str, review: Dict[str, Any], action: str = "approve"):
        await post(path + "/" + action, {"revision": review["revision"], "maximum_calls": review["calls"]["maximum"]})

    async def submit_audio(rows: List[Dict[str, Any]], options: Dict[str, Any], workbench: str, retries: int = 0) -> str:
        value = {
            "workflow": "voices",
            "node_id": "w",
            "workbench": workbench,
            "owner": token,
            "submission_id": uuid.uuid4().hex,
            "sources": rows,
            "options": options,
        }
        if retries:
            for field in ("owner", "submission_id", "workbench"):
                await post("/analyze-audio", {k: v for k, v in value.items() if k != field}, 400)
            for invalid in (
                {"prompt": {}},
                {"options": {**audio, "agent": "codex"}},
                {"options": {**audio, "mode": "transcribe"}},
                {"options": {"mode": "voice_profile", "saved": []}},
                {"sources": [rows[0], rows[0]]},
                {"sources": [{**rows[0], "include_audio": True}]},
                {"sources": [{**rows[0], "muted": True}]},
                {"sources": [{**rows[0], "kind": "video", "path": "soundtrack.mkv"}]},
                {"sources": [{**rows[0], "path": "../voice.wav"}]},
            ):
                await post("/analyze-audio", {**value, **invalid}, 400)
        pending = await post("/analyze-audio", value, 202)
        assert await post("/analyze-audio", value, 202) == pending
        if retries:
            await post("/analyze-audio", {**value, "workbench": "director"}, 409)
            identity = {key: value[key] for key in ("owner", "submission_id", "workflow", "node_id")}
            await post("/generate", {**identity, "prompt": {}, "options": {"agent": "codex"}}, 409)
        return "/jobs/" + pending["id"]

    async def analyze(
        rows: List[Dict[str, Any]],
        ids: Optional[List[str]] = None,
        *,
        workbench: str = "prompt",
        options: Optional[Dict[str, Any]] = None,
        retries: int = 0,
    ) -> Tuple[str, Dict[str, Any]]:
        before = len(uploads)
        path = await submit_audio(rows, options or audio, workbench, retries)
        review = (await poll(path, "awaiting_approval"))["review"]
        assert not calls and len(uploads) == before
        if ids is not None:
            assert review["stage"] == "audio" and "writing_model" not in review and "writing_destination" not in review
            for bad in (["silent"], ["a", "a"]):
                await post(path + "/approve", {"revision": review["revision"], "audio_ids": bad}, 400)
            decision = {"revision": review["revision"], "audio_ids": ids}
            assert (await client.post("/arisu/workbench" + path + "/approve", json=decision)).status == 404
            await post(path + "/approve", decision)
            await post(path + "/approve", decision, 409)
            failures = set()
            for attempt in range(retries):
                retry_review = (await poll(path, "retry_available"))["review"]
                assert not calls and retry_review["stage"] == "audio" and len(uploads) == before + attempt + 1
                # Distinguish transport, JSON and trait failures without exposing provider data.
                [reason] = {row["error"] for row in retry_review["audio"] if row["retryable"]}
                logs = owner.agents.read_logs(job=path.split("/")[-1])["lines"]
                assert reason and reason not in failures and reason in logs[-1]
                assert "private-field" not in str((retry_review, logs))
                failures.add(reason)
                await post(path + "/retry", {**decision, "revision": retry_review["revision"]})
            review = (await poll(path, "awaiting_approval"))["review"]
        assert review["stage"] == "audio_result" and not calls
        return path, review

    async def checked(path: str, review: Dict[str, Any], identifier: str) -> Dict[str, Any]:
        return (await post(path + "/check-audio", {"revision": review["revision"], "id": identifier}))["result"]

    async def finish(path: str, review: Dict[str, Any]) -> Dict[str, Any]:
        await post(path + "/approve", {"revision": review["revision"], "maximum_calls": 1}, 400)
        await post(path + "/approve", {"revision": review["revision"]})
        state = await poll(path, "complete")
        assert not state["draft"] and not calls and not state["calls_started"]
        return state["audio"]

    # Cancel an in-flight exchange. The call may be billable, but Activity must not report a service error.
    started = threading.Event()

    async def hold_upload(*_args: Any) -> GenerationResult:
        started.set()
        return await asyncio.Future()

    with patch.context() as pending:
        pending.setattr(agent_api, "_send", hold_upload)
        path = await submit_audio(copies, audio, "prompt")
        approval = await poll(path, "awaiting_approval")
        await post(path + "/approve", {"revision": approval["review"]["revision"], "audio_ids": ["a"]})
        assert await asyncio.to_thread(started.wait, 5)
        await post("/release", {"id": approval["id"]})
        cancelled = await poll(path, "cancelled")
        logs = owner.agents.read_logs(job=approval["id"])
        assert cancelled["audio"]["uncertain"] and logs["state"] == "cancelled"
        assert not any(line.startswith("[error]") for line in logs["lines"]), logs["lines"]

    patch.setattr(agent_api, "exchange", exchange)
    # Deduplicate the selected interval, then review and save each source independently.
    path, review = await analyze(copies, ["a", "copy"], retries=3)
    prompt_saved = {"mode": "voice_profile", "saved": [await checked(path, review, key) for key in ("a", "copy")]}
    edits = [
        {
            "id": "a",
            "selected": True,
            "voice_profile": {**traits, "pitch": None, "texture": "slightly husky"},
            "speaking_style": {**style, "vocal_character": "airy", "accent": None},
            "delivery_keys": [],
        },
        {"id": "copy", "selected": False, "voice_profile": traits, "speaking_style": style, "delivery_keys": []},
    ]
    revised = (await post(path + "/review-audio", {"revision": review["revision"], "edits": edits}))["review"]
    await post(path + "/approve", {"revision": review["revision"]}, 409)
    saved = await checked(path, revised, "a")
    await post(path + "/check-audio", {"revision": revised["revision"], "id": "copy"}, 400)
    assert saved["voice_profile"] == edits[0]["voice_profile"] and saved["observed_delivery"]["tone"] == "calm"
    assert saved["speaking_style"] == edits[0]["speaking_style"] and saved["observed_delivery"]["emotion"] == "relief"
    summary = await finish(path, revised)
    assert summary["calls_started"] == len(uploads) == 4 and Decimal(summary["usage"]["cost"]) == Decimal("0.08")
    assert summary["usage"]["prompt_tokens"] == 7 and summary["uncertain"]
    path, review = await analyze(copies)
    assert all(row["cached"] and row["voice_profile"] == traits for row in review["audio"])
    assert not (await finish(path, review))["calls_started"]

    # Make writing backends available only after the standalone job has completed.
    patch.setattr(owner.profiles, "native", SimpleNamespace(resolve=local, generate=native))
    patch.setattr(owner.agents, "generate", cli)
    patch.setattr(owner.agents, "require_current_image", lambda provider: cli_info["image_id"])
    available = {
        key: {**cli_info, "ready": True, "selection": {"model": key, "effort": "low"}, "models": [{"id": key}, {"id": key + "-second"}]}
        for key in providers[2:]
    }
    patch.setattr(owner.agents, "status", lambda: {"docker": True, "agents": available})
    roles = {
        "api": save("api", {**remote, "capabilities": limits}),
        "native": save("native", {"label": "Local", "model_id": "native", "model_revision": "installed", "options": {}}),
        "codex": {"agent": "codex"},
        "grok": {"agent": "grok"},
    }
    second = {
        "api": save("api", {**remote, "label": "Second", "model": "api-second", "capabilities": limits}),
        "native": save("native", {"label": "Second local", "model_id": "native-second", "model_revision": "installed", "options": {}}),
    }
    for provider in providers:
        calls.clear()
        path = await start(provider, analysis=prompt_saved)
        review = (await poll(path, "awaiting_approval"))["review"]
        assert review["stage"] == "prompt" and not calls and len(uploads) == 4
        a, duplicate = review["audio"]
        assert duplicate["analysis"]["source_id"] == "copy" and duplicate["note"] == ""
        assert a["voice_profile"] == traits and "observed_delivery" not in a["analysis"] and a["saved"] and not a["cached"]
        assert a["analysis"]["speaking_style"] == {key: text for key, text in style.items() if text}
        update = {"revision": review["revision"], "edits": edits}
        await post(path + "/review-audio", {**update, "edits": [{**edits[0], "id": "silent"}, edits[1]]}, 400)
        bad = {**edits[0], "speaking_style": {**style, "dialect": "<Audio 2>"}}
        await post(path + "/review-audio", {**update, "edits": [bad, edits[1]]}, 400)
        revised = (await post(path + "/review-audio", update))["review"]
        await post(path + "/approve", {"revision": review["revision"], "maximum_calls": 1}, 409)
        assert await checked(path, revised, "a") == saved
        await post(path + "/check-audio", {"revision": revised["revision"], "id": "copy"}, 400)
        voice = revised["audio"][0]
        assert voice["note"] == note and "note" not in saved
        assert voice["analysis"]["voice_profile"] == {"timbre": "warm", "texture": "slightly husky"}
        assert voice["analysis"]["speaking_style"] == {"vocal_character": "airy", "articulation": "precise", "language": "Mandarin Chinese"}
        assert not calls and len(uploads) == 4
        # The writing job still has its full retry budget after all three audio retries.
        retries = 3 if provider == "api" else 0
        rejected.extend([True] * retries)
        await authorize(path, revised)
        for _ in range(retries):
            retry_review = (await poll(path, "retry_available"))["review"]
            assert retry_review["audio_preview"][0]["analysis"] == voice["analysis"]
            await authorize(path, retry_review, "retry")
        state = await poll(path, "complete")
        assert state["calls_started"] == len(calls) == retries + 1 and not state["audio"]["calls_started"]
        for actual, stage, context in calls:
            assert (actual, stage) == (provider, "prompt")
            ref, excluded = context["references"]
            assert ref["note"] == note and ref["audio_analysis"] == voice["analysis"] and "audio_analysis" not in excluded
            assert context["hybrid_tags"] == {"<Audio 1>": "a", "<Audio 2>": "copy"}

    calls.clear()
    path, review = await analyze(sources, ["a", "b"], workbench="director")
    film_saved = {"mode": "voice_profile", "saved": [await checked(path, review, key) for key in ("a", "b")]}
    assert (await finish(path, review))["calls_started"] == 2
    for director in providers:
        for writer in providers:
            for task in ("plan", "refine"):
                case = director, writer, task
                calls.clear()
                path = await start(*case, analysis=film_saved)
                initial = case == ("api", "api", "plan")
                review = (await poll(path, "awaiting_approval"))["review"]
                assert review["stage"] == task and review["calls"]["maximum"] == 1 and not calls, case
                assert review["model"] == director and len(uploads) == 6, case
                if initial:
                    edits = [
                        {
                            "id": r["id"],
                            "selected": True,
                            "voice_profile": r["voice_profile"],
                            "speaking_style": r["speaking_style"] if r["id"] == "a" else dict.fromkeys(style),
                            "delivery_keys": ["pace", "emotion"],
                        }
                        for r in review["audio"]
                    ]
                    review = (await post(path + "/review-audio", {"revision": review["revision"], "edits": edits}))["review"]
                expected = {r["id"]: r["analysis"] for r in review["audio"]}
                assert list(expected) == (["a", "b"] if task == "plan" else ["a"]), case
                if initial:
                    assert expected["a"]["observed_delivery"] == {"pace": "slow", "emotion": "relief"}
                    assert "speaking_style" not in expected["b"]
                await authorize(path, review)
                batch = (await poll(path, "awaiting_revised_approval"))["review"]
                expected_model = writer + "-second" if task == "refine" and director == writer else writer
                assert batch["model"] == expected_model, case
                assert len(calls) == 1 and calls[0][:2] == (director, task), case
                assert [r["audio_analysis"] for r in calls[0][2]["references"]] == list(expected.values()), case
                ids = "baaa" if task == "plan" else "a"
                assert batch["calls"]["maximum"] == 1 + len(ids) and batch["stage"] == "write", case
                assert [s["audio"][0]["analysis"] for s in batch["segments"]] == [expected[i] for i in ids], case
                retry = task == "refine"
                if retry:
                    rejected.append(True)
                await authorize(path, batch)
                if retry:
                    retry_review = (await poll(path, "retry_available"))["review"]
                    assert retry_review["audio_preview"][0]["analysis"] == expected["a"], case
                    await authorize(path, retry_review, "retry")
                result = await poll(path, "complete")
                assert result["calls_started"] == 1 + len(ids) + int(retry) and not result["audio"]["calls_started"], case
                for (actual, stage, context), identifier in zip(calls[1:], ids + "a" * retry, strict=True):
                    [row] = context["references"]
                    assert (actual, stage, row["id"], row["audio_analysis"]) == (writer, "write", identifier, expected[identifier]), case
                if task == "plan":
                    film.update(segments=json.loads(result["draft"])["segments"], selected="shot1")
    calls.clear()
    clip = {"start": 0.2, "end": 0.6}
    film["segments"][1]["bindings"][0]["clip"] = clip
    path, review = await analyze([{**sources[0], "clip": clip}], ["a"], workbench="director")
    cropped = await checked(path, review, "a")
    await finish(path, review)
    path = await start("codex", "grok", "refine", analysis={"mode": "voice_profile", "saved": [cropped]})
    review = (await poll(path, "awaiting_approval"))["review"]
    assert len(uploads) == 7 and review["audio"][0]["start"] == 0.2
    edit = {"id": "a", "selected": True, "voice_profile": dict.fromkeys(traits), "speaking_style": style, "delivery_keys": ["emotion"]}
    review = (await post(path + "/review-audio", {"revision": review["revision"], "edits": [edit]}))["review"]
    assert review["audio"][0]["analysis"]["observed_delivery"] == {"emotion": "relief"}
    cropped = await checked(path, review, "a")
    await post("/release", {"id": path.split("/")[-1]})
    await poll(path, "cancelled")
    path = await start("codex", analysis=prompt_saved, mixed=True)
    review = (await poll(path, "awaiting_approval"))["review"]
    [voice] = review["audio"]
    assert voice["id"] == "a" and voice["saved"]
    await authorize(path, review)
    await poll(path, "complete")
    [(_, _, mixed)] = calls
    assert mixed["hybrid_tags"] == {"<Video 1>": "movie", "<Audio 1>": "movie", "<Audio 2>": "a"}
    movie, independent = mixed["references"]
    assert "audio_analysis" not in movie and independent["audio_analysis"] == voice["analysis"]
    calls.clear()
    # Unsaved results in the same session cannot enter writing, even with a matching sample.
    path = await start("codex", analysis={"mode": "voice_profile", "saved": []})
    review = (await poll(path, "awaiting_approval"))["review"]
    assert review["stage"] == "prompt" and all(row["analysis"] is None for row in review["audio"])
    await post("/release", {"id": path.split("/")[-1]})
    await poll(path, "cancelled")
    # A saved correction wins over a live raw cache hit. Reanalysis still requires an explicit upload.
    for reanalyze, ids in ((False, []), (True, []), (True, ["a"])):
        options = {**audio, "saved": [saved], "reanalyze": reanalyze}
        path, review = await analyze(copies, ids if reanalyze else None, options=options)
        a, duplicate = review["audio"]
        assert a["voice_profile"] == (traits if ids else saved["voice_profile"]) and a["saved"] == (not ids)
        assert a["speaking_style"] == (style if ids else saved["speaking_style"])
        assert not duplicate["saved"] and duplicate["cached"] == (not reanalyze) and not calls
        await post("/release", {"id": path.split("/")[-1]})
        await poll(path, "cancelled")
    assert len(uploads) == 8
    await post("/clear-audio-cache", {"workflow": "voices", "node_id": "w"})

    # Reopen without selecting an analysis service. Match the effective trim of the selected segment.
    persisted = {"mode": "voice_profile", "saved": [saved, cropped]}
    path, review = await analyze([sources[0]], options=persisted)
    edit_saved = {**edit, "voice_profile": traits, "delivery_keys": []}
    revised = (await post(path + "/review-audio", {"revision": review["revision"], "edits": [edit_saved]}))["review"]
    assert await checked(path, revised, "a") == {**saved, "voice_profile": traits, "speaking_style": style}
    assert not (await finish(path, revised))["calls_started"]
    path = await start("codex", "grok", "refine", analysis=persisted, workflow="reopened")
    review = (await poll(path, "awaiting_approval"))["review"]
    [restored] = review["audio"]
    assert restored["saved"] and restored["voice_profile"] == cropped["voice_profile"] and not calls
    assert "voice_profile" not in restored["analysis"] and "observed_delivery" not in restored["analysis"]
    assert restored["analysis"]["speaking_style"]["accent"] == "Sichuan accent"
    await authorize(path, review)
    batch = (await poll(path, "awaiting_revised_approval"))["review"]
    assert batch["segments"][0]["audio"][0]["analysis"] == restored["analysis"]
    await authorize(path, batch)
    await poll(path, "complete")
    assert [context["references"][0]["audio_analysis"] for _, _, context in calls] == [restored["analysis"]] * 2
    calls.clear()
    # One recording, two clip selections. Return to the original Director only after a new approval.
    for director, writer in (("codex", "api"), ("api", "grok"), ("native", "api")):
        path = await start(director, writer, "revise", analysis=persisted, workflow="reopened")
        initial = (await poll(path, "awaiting_approval"))["review"]
        assert initial["model"] == director and not calls
        assert [await checked(path, initial, row["id"]) for row in initial["audio"]] == [cropped, saved]
        await authorize(path, initial)
        batch = (await poll(path, "awaiting_revised_approval"))["review"]
        assert batch["model"] == writer and batch["calls"]["maximum"] == 3 and len(calls) == 1
        assert [row["id"] for row in batch["segments"]] == whisper["segment_ids"]
        await authorize(path, batch)
        state = await poll(path, "awaiting_revised_approval")
        review = state["review"]
        assert not state["draft"] and review["model"] == director and review["calls"]["maximum"] == 4
        assert [(name, stage) for name, stage, _ in calls] == [(director, "revise"), (writer, "write"), (writer, "write")]
        trimmed, full = (context for _, _, context in calls[1:])
        assert trimmed["references"][0]["audio_analysis"] == restored["analysis"]
        assert full["references"][0]["audio_analysis"]["source_id"] == "a"
        assert full["references"][0]["audio_analysis"]["voice_profile"]["timbre"] == saved["voice_profile"]["timbre"]
        await authorize(path, review)
        retry = await poll(path, "retry_available")
        assert not retry["draft"] and retry["review"]["stage"] == "review" and retry["review"]["model"] == director
        await authorize(path, retry["review"], "retry")
        result = await poll(path, "complete")
        assert result["calls_started"] == 5 and len(uploads) == 8
        assert [(name, stage) for name, stage, _ in calls[3:]] == [(director, "review")] * 2
        assert all(context["director"]["suggestion_targets"] == ["shot0", "shot2"] for _, _, context in calls[3:])
        reviewed = calls[-1][2]
        assert reviewed == {**calls[-2][2], "retry_feedback": reviewed["retry_feedback"]}
        assert reviewed["references"] == calls[0][2]["references"]
        assert [row["prompt"] for row in reviewed["director"]["segments"]] == [h3_prompt("快跑！"), h3_prompt("Whisper: 快跑！")] * 2
        assert json.loads(result["draft"])["review"]["checks"][0]["segment_ids"] == whisper["segment_ids"]
        calls.clear()
    stale = {"mode": "voice_profile", "saved": [{**saved, "end": 60}, {**saved, "id": "copy"}]}
    # Filtering out every incompatible record must retain the review even for a CLI writer.
    for provider, selection in (("native", stale), ("codex", {"mode": "voice_profile", "saved": []})):
        path = await start(provider, analysis=selection, workflow="reopened")
        review = (await poll(path, "awaiting_approval"))["review"]
        assert all(row["analysis"] is None and row["error"] for row in review["audio"])
        assert review["audio"][0]["note"] == note and not calls and len(uploads) == 8
        await post("/release", {"id": path.split("/")[-1]})
        await poll(path, "cancelled")
    path = await start("api", analysis=persisted, workflow="reopened")
    review = (await poll(path, "awaiting_approval"))["review"]
    a, duplicate = review["audio"]
    assert a["voice_profile"] == saved["voice_profile"] and "observed_delivery" not in a["analysis"]
    assert not duplicate["analysis"] and duplicate["error"] and not calls
    cleared = {**edit, "speaking_style": dict.fromkeys(style)}
    review = (await post(path + "/review-audio", {"revision": review["revision"], "edits": [cleared]}))["review"]
    assert review["audio"][0]["analysis"] is None and review["audio"][0]["note"] == note
    await post(path + "/check-audio", {"revision": review["revision"], "id": "a"}, 400)
    edited = {**a["voice_profile"], "timbre": "darker"}
    restored_edit = {**edit, "voice_profile": edited, "speaking_style": a["speaking_style"], "delivery_keys": []}
    review = (await post(path + "/review-audio", {"revision": review["revision"], "edits": [restored_edit]}))["review"]
    replacement = await checked(path, review, "a")
    assert review["audio"][0]["note"] == note and replacement == {**saved, "voice_profile": edited}
    (root / "voice.wav").rename(root / "old.wav")
    make_audio(root / "voice.wav")
    await post(path + "/check-audio", {"revision": review["revision"], "id": "a"}, 409)
    await post(path + "/approve", {"revision": review["revision"], "maximum_calls": 1}, 409)
    await post("/release", {"id": path.split("/")[-1]})
    await poll(path, "cancelled")
    path = await start("native", analysis=persisted, workflow="reopened")
    review = (await poll(path, "awaiting_approval"))["review"]
    assert all(row["analysis"] is None and row["error"] for row in review["audio"])
    await post("/release", {"id": path.split("/")[-1]})
    await poll(path, "cancelled")
    (root / "old.wav").replace(root / "voice.wav")
    await post("/clear-audio-cache", {"workflow": "voices", "node_id": "w"})
    path, review = await analyze(copies, [])
    assert all(row["analysis"] is None for row in review["audio"]) and len(uploads) == 8 and not calls
    await post("/release", {"id": path.split("/")[-1]})
    await poll(path, "cancelled")

    # The service can disappear mid-batch. Stop uploads and let the owner edit and save the successful clip.
    async def retire_service(profile: Dict[str, Any], *args: Any, **kwargs: Any) -> GenerationResult:
        response = await exchange(profile, *args, **kwargs)
        owner.profiles.change({"action": "delete", "kind": "audio", "id": profile["id"], "revision": profile["revision"], "confirm": True})
        return response

    service = {"kind": "audio", "id": audio["selection_id"], "revision": audio["revision"]}
    temporary = (await post("/profiles", {**service, "action": "duplicate"}))["profile"]
    patch.setattr(agent_api, "exchange", retire_service)
    options = {**audio, "selection_id": temporary["id"], "revision": temporary["revision"]}
    path, review = await analyze(sources, ["a", "b"], options=options)
    assert review["audio"][1]["error"] and review["audio"][1]["analysis"] is None
    revised = (await post(path + "/review-audio", {"revision": review["revision"], "edits": [restored_edit]}))["review"]
    result = await checked(path, revised, "a")
    assert result["voice_profile"] == edited
    assert (await finish(path, revised))["calls_started"] == 1 and len(uploads) == 9

    # A changed profile blocks approval of a new upload, but not continuing with saved text.
    path = await submit_audio(sources, {**audio, "saved": [result]}, "director")
    review = (await poll(path, "awaiting_approval"))["review"]
    updated = {**remote, "protocol": "audio_chat", "model": "another"}
    changed = (await post("/profiles", {**service, "action": "edit", "profile": updated}))["profile"]
    await post(path + "/approve", {"revision": review["revision"], "audio_ids": ["b"]}, 409)
    await post(path + "/approve", {"revision": review["revision"], "audio_ids": []})
    review = (await poll(path, "awaiting_approval"))["review"]
    assert await checked(path, review, "a") == result
    assert not (await finish(path, review))["calls_started"] and len(uploads) == 9
    for row in profiles:
        if row["kind"] == "audio":
            row = changed
        owner.profiles.change({"action": "delete", "kind": row["kind"], "id": row["id"], "revision": row["revision"], "confirm": True})
