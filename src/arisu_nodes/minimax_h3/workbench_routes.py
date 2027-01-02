"""Same-origin Workbench actions; GPU preparation uses ComfyUI's existing queue."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any, Dict

import execution
import folder_paths
from aiohttp import web

from ..common.http import body as json_body
from ..common.http import require_same_origin
from ..common.paths import image_roots
from . import agent_api, agent_native, voice_media, voice_service, workbench_execution
from .agent_activity import AgentBusy
from .agent_backends import GenerationRequest
from .agent_budget import token_estimate
from .agent_generation import dispatch
from .core import h3_json, preparation_graph, profile_reference, workbench_options
from .director_task import DirectorTask, writing_catalog
from .workbench import Workbench, skill_catalog

logger = logging.getLogger(__name__)


def _decode(raw: bytes) -> Any:
    """Reject ambiguous settings and approvals without reflecting private request fields."""
    try:
        return h3_json(raw.decode("utf-8"))
    except ValueError:
        raise ValueError("Invalid Workbench JSON.") from None


async def body(request: web.Request) -> Dict[str, Any]:
    """Apply strict JSON handling to every Workbench action."""
    return await json_body(request, decode=_decode)


def register_routes(server: Any, owner: Workbench):
    """Register bounded actions without exposing Docker's general command surface."""
    routes = server.routes
    tasks = set()
    owner.server = server
    owner.profiles.native = agent_native
    submissions = asyncio.Lock()

    def owned(request: web.Request, identifier: str) -> Any:
        require_same_origin(request)
        job = owner.get(identifier)
        if job.owner_token and request.headers.get("X-Arisu-Owner") != job.owner_token:
            raise ValueError("Unavailable job.")
        return job

    def explicit(value: Dict[str, Any], cancelled: threading.Event) -> Dict[str, Any]:
        agent, operation = value.get("agent"), value.get("action")
        if agent == "native" and operation == "refresh" and set(value) == {"agent", "action"}:
            return {"native": agent_native.catalog()}
        fields = {"agent", "action", "id", "revision"}
        if operation == "test" and value.get("confirm") is True:
            fields.add("confirm")
            if agent == "native":
                fields.add("options")
        elif operation != "models" or agent != "api":
            raise ValueError("Confirm a test completion or choose model listing.")
        if set(value) - fields:
            raise ValueError("Unsupported settings action fields.")
        options = {"agent": agent, **profile_reference(value.get("id"), value.get("revision"))}
        if not owner.agents.guard.acquire(blocking=False):
            raise AgentBusy("Workbench is busy")
        try:
            if "options" in value:
                # Only the confirmed synthetic test can use an unsaved local model.
                selection = agent_native.resolve(options["selection_id"], value["options"])
                if selection["revision"] != options["revision"]:
                    raise AgentBusy("Local model changed. Refresh Settings.")
            else:
                selection = owner.profiles.resolve(options)
            if operation == "models":
                key = owner.profiles.credential(selection)
                return {"models": asyncio.run(agent_api.exchange(selection, key, None, time.monotonic() + 30, cancelled))}
            if agent == "audio":
                key = owner.profiles.credential(selection)
                deadline = time.monotonic() + owner.generation_timeout
                try:
                    _, usage = voice_service.analyze(selection, key, voice_media.silent_sample(), deadline, cancelled, operations=None)
                except agent_api.OutputTokenLimit:
                    raise ValueError("The audio reply was cut short. Increase Output limit (tokens) and test again.") from None
                return {"success": True, "usage": usage}
            request = GenerationRequest("test", "Write one short synthetic camera direction.", "Pan slowly across a blue cube.", ())
            token_estimate(
                len(request.text) + len(request.system),
                0,
                selection["capabilities"]["context_tokens"],
                selection["generation"]["output_tokens"],
            )
            job = SimpleNamespace(id=uuid.uuid4().hex, node_id="1", phase="test", options=options, selection=selection, cancelled=cancelled)
            data = agent_api.payload(selection, request) if agent == "api" else None
            # Streaming tests also require model output within each profile timeout.
            deadline = time.monotonic() + (owner.generation_timeout if agent == "api" else 120)
            try:
                result = dispatch(owner, job, request, data, deadline)
            except agent_api.OutputTokenLimit as error:
                # Only the settings test can confirm connectivity without a complete answer.
                return {"success": True, "truncated": True, "usage": error.usage}
            return {"success": True, "usage": result.usage}
        finally:
            owner.agents.guard.release()

    async def reap():
        while True:
            await asyncio.sleep(60)
            await asyncio.to_thread(owner.reap)

    async def startup(app: web.Application):
        app["arisu_workbench_reaper"] = asyncio.create_task(reap())

    async def cleanup(app: web.Application):
        task = app.get("arisu_workbench_reaper")
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await asyncio.to_thread(owner.close)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    if getattr(server, "app", None) is not None:
        server.app.on_startup.append(startup)
        server.app.on_cleanup.append(cleanup)

    def spawn(function: Any, *args: Any):
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        tasks.add(task)

        def completed(done: asyncio.Task):
            tasks.discard(done)
            if not done.cancelled() and done.exception():
                logger.error("Workbench background operation failed", exc_info=done.exception())

        task.add_done_callback(completed)

    @routes.get("/arisu/workbench/status")
    async def status(request: web.Request) -> web.Response:
        value = dict(await asyncio.to_thread(owner.agents.status))
        value["agents"] = {
            agent: {k: v for k, v in info.items() if k not in ("image_id", "instructions")}
            for agent, info in value.get("agents", {}).items()
        }
        value["native"] = await asyncio.to_thread(agent_native.catalog)
        value["profiles"] = await asyncio.to_thread(owner.profiles.public, value["native"])
        skills = await asyncio.to_thread(skill_catalog, owner.directory)
        value["writing_skills"] = list((await asyncio.to_thread(writing_catalog, skills)).values())
        directors = await asyncio.to_thread(skill_catalog, owner.directory, directors=True)
        for field, catalog in (("skills", skills), ("director_skills", directors)):
            value[field] = [{"id": key, "name": path.name, "source": key.split(":", 1)[0]} for key, path in catalog.items()]
        return web.json_response(value, headers={"Cache-Control": "no-store"})

    @routes.get("/arisu/workbench/logs")
    async def logs(request: web.Request) -> web.Response:
        try:
            cursor = int(request.query.get("cursor", "0"))
            if cursor < 0:
                raise ValueError("negative cursor")
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid log cursor") from None
        identifier = request.query.get("job", "")
        page = owner.agents.read_logs(request.query.get("session", ""), cursor, identifier)
        # Check the returned session so an operation change cannot expose another
        # workflow's generation transcript to shared settings polls or a stale job.
        if page.get("job"):
            if not identifier:
                page = {"session": "", "lines": [], "cursor": 0, "more": False}
            else:
                try:
                    owned(request, identifier)
                except ValueError:
                    raise web.HTTPNotFound() from None
        return web.json_response(page, headers={"Cache-Control": "no-store"})

    @routes.post("/arisu/workbench/profiles")
    async def profiles(request: web.Request) -> web.Response:
        try:
            result = await asyncio.to_thread(owner.profiles.change, await body(request))
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        except AgentBusy as error:
            return web.json_response({"error": str(error)}, status=409)
        except (UnicodeError, TypeError, KeyError, OSError, RecursionError):
            return web.json_response({"error": "Invalid profile or unavailable server configuration."}, status=400)
        except ValueError as error:
            return web.json_response({"error": str(error)}, status=400)

    @routes.post("/arisu/workbench/action")
    async def action(request: web.Request) -> web.Response:
        try:
            value = await body(request)
            agent, operation = value.get("agent"), value.get("action")
            if agent in ("api", "native", "audio"):
                cancelled = threading.Event()
                task = asyncio.create_task(asyncio.to_thread(explicit, value, cancelled))
                tasks.add(task)
                try:
                    # ComfyUI can keep the handler alive after the browser aborts a test.
                    while operation == "test" and not task.done():
                        transport = request.transport
                        if transport is None or transport.is_closing():
                            cancelled.set()
                            break
                        await asyncio.wait((task,), timeout=0.1)
                    return web.json_response(await asyncio.shield(task))
                except asyncio.CancelledError:
                    cancelled.set()
                    await asyncio.gather(task, return_exceptions=True)
                    raise
                finally:
                    tasks.discard(task)
            owner.agents.image(agent)
            if operation == "configure":
                await asyncio.to_thread(owner.agents.configure, agent, value.get("model"), value.get("effort"), value.get("context_window"))
            else:
                if operation not in ("build", "update", "login", "logout", "remove"):
                    raise ValueError("unsupported agent action")
                if operation == "remove" and value.get("confirm") is not True:
                    raise ValueError("confirm complete removal")
                if not owner.agents.guard.acquire(blocking=False):
                    raise AgentBusy("Workbench is busy")
                spawn(owner.agents.manage, agent, operation, True)
            return web.json_response({"accepted": True})
        except AgentBusy as error:
            return web.json_response({"error": str(error)}, status=409)
        except (ValueError, TypeError) as error:
            return web.json_response({"error": str(error)}, status=400)
        except web.HTTPException:
            raise
        except Exception:  # noqa: BLE001 - provider exceptions may contain credentials
            logger.error("Workbench settings failed")
            return web.json_response({"error": "Agent settings failed; see server logs."}, status=500)

    @routes.post("/arisu/workbench/generate")
    async def generate(request: web.Request) -> web.Response:
        return await submit(request, analyze=False)

    @routes.post("/arisu/workbench/analyze-audio")
    async def analyze_audio(request: web.Request) -> web.Response:
        return await submit(request, analyze=True)

    async def submit(request: web.Request, *, analyze: bool) -> web.Response:
        """Share owner-scoped admission and cleanup while keeping audio outside the graph and queue."""
        locked = False
        job = None
        reservation = None
        started = False
        try:
            value = await body(request)
            node_id = value.get("node_id")
            workflow = value.get("workflow")
            if not isinstance(node_id, str) or not isinstance(workflow, str) or not 1 <= len(workflow) <= 160:
                raise ValueError("invalid workflow identity")
            analysis_workbench = value.get("workbench") if analyze else ""
            if analyze and (analysis_workbench not in ("prompt", "director") or not 1 <= len(node_id) <= 256 or "sources" not in value):
                raise ValueError("Select a Workbench and independent audio sources.")
            options = value.get("options")
            if not isinstance(options, dict):
                raise TypeError("Invalid Workbench options.")
            role_options = not options.keys().isdisjoint({"writer", "model", "effort"})
            if role_options and "director" not in value:
                raise ValueError("Role options require Director Workbench.")
            direct = options.get("agent") in ("native", "api")
            owned_submission = (
                analyze or direct or role_options or "audio_analysis" in options or "owner" in value or "submission_id" in value
            )
            if owned_submission:
                token, submission = value.get("owner"), value.get("submission_id")
                if not all(isinstance(key, str) and re.fullmatch("[A-Za-z0-9_-]{24,160}", key) for key in (token, submission)):
                    raise ValueError("Missing owner or submission ID.")
                fields = {"workbench", "sources"} if analyze else {"director", "prompt"}
                if set(value) - {"owner", "submission_id", "workflow", "client_id", "options", "node_id", *fields}:
                    raise ValueError("Unexpected Workbench submission field.")
                await submissions.acquire()
                locked = True
                with owner.lock:
                    for existing in owner.jobs.values():
                        if existing.owner_token == token and existing.submission_id == submission:
                            if (
                                existing.node_id != node_id
                                or existing.workflow != workflow
                                or existing.analysis_workbench != analysis_workbench
                            ):
                                raise AgentBusy("Submission belongs to another workflow or operation.")
                            return web.json_response({"id": existing.id, "prompt_id": existing.prompt_id}, status=202)
            roots = image_roots(folder_paths.get_input_directory(), folder_paths.get_output_directory())
            if analyze:
                task = asyncio.to_thread(owner.create_audio, node_id, workflow, analysis_workbench, options, value["sources"], roots)
            else:
                director = None
                if "director" in value:
                    if not owned_submission:
                        # Older CLI clients also submitted unrelated single-clip settings.
                        options = {"agent": options.get("agent", "codex")}
                    skills = await asyncio.to_thread(skill_catalog, owner.directory)
                    director = await asyncio.to_thread(DirectorTask.capture, value["director"], value.get("prompt"), node_id, skills)
                    graph = {}
                else:
                    options = workbench_options(options)
                    graph = preparation_graph(value.get("prompt"), node_id, options["motion_enabled"])
                task = asyncio.to_thread(owner.create, node_id, workflow, options, graph, director)
            reservation = asyncio.create_task(task)
            job = await asyncio.shield(reservation)
            if owned_submission:
                job.owner_token, job.submission_id = token, submission
            if not analyze:
                job.cpu_context = True
                job.context_graph = graph
                job.roots = roots
            prompt_id = None
            if not analyze and not director and "context_latent" in graph[node_id]["inputs"]:
                motion = workbench_execution.private_graph(node_id, preparation=graph[node_id]["inputs"])
                motion_graph = preparation_graph({**graph, **motion}, node_id)
                job.graph = motion_graph
                prompt_id = str(uuid.uuid4())
                valid = await execution.validate_prompt(prompt_id, motion_graph, [node_id])
                if not valid[0]:
                    raise ValueError("preparation inputs are invalid; check the connected loaders")
                job.vae_revision = await asyncio.to_thread(workbench_execution.vae_identity, job)
                workbench_execution.register(prompt_id, job, motion_graph)
                number = server.number
                server.number += 1
                queue = server.prompt_queue

                def preparation_finished() -> bool:
                    if job.cancelled.is_set():
                        queue.delete_queue_item(lambda entry: entry[1] == prompt_id)
                    running, pending = queue.get_current_queue()
                    finished = not any(entry[1] == prompt_id for entry in running + pending)
                    if finished:
                        workbench_execution.discard(prompt_id)
                    return finished

                try:
                    queue.put((number, prompt_id, motion_graph, {"client_id": value.get("client_id")}, [node_id], {}))
                except BaseException:
                    workbench_execution.discard(prompt_id)
                    raise
                job.queue_finished = preparation_finished
            else:
                job.prepared.set()
                job.preparation_done.set()
            job.prompt_id = prompt_id
            spawn(owner.execute, job)
            started = True
            return web.json_response({"id": job.id, "prompt_id": prompt_id}, status=202)
        except asyncio.CancelledError:
            # A disconnected request cannot abandon a reservation still running in a thread.
            if job is None and reservation is not None:
                try:
                    job = await reservation
                except Exception:
                    logger.exception("Cancelled Workbench reservation failed")
            if job is not None and not started:
                job.cancelled.set()
                spawn(owner.execute, job)
            raise
        except AgentBusy as error:
            return web.json_response({"error": str(error)}, status=409)
        except web.HTTPRequestEntityTooLarge:
            if analyze:
                return web.json_response({"error": "The audio selection exceeds 1 MiB. Shorten notes or select fewer sources."}, status=413)
            return web.json_response(
                {"error": "The generation request exceeds the 1 MiB input budget. Shorten the film, notes, or asset library."}, status=413
            )
        except web.HTTPException:
            raise
        except Exception as error:
            if job:
                job.error = "Preparation could not be queued."
                job.prepared.set()
                spawn(owner.execute, job)
            if isinstance(error, (ValueError, TypeError, KeyError)):
                return web.json_response({"error": str(error)}, status=400)
            logger.exception("Workbench submission failed")
            operation = "audio analysis" if analyze else "prompt generation"
            return web.json_response({"error": f"Unable to prepare {operation}."}, status=500)

        finally:
            if locked:
                submissions.release()

    @routes.get("/arisu/workbench/jobs/{identifier}/preview/{asset}")
    async def preview(request: web.Request) -> web.Response:
        try:
            job = owned(request, request.match_info["identifier"])
            if not job.generation or not job.owner_token:
                raise ValueError
            image = await asyncio.to_thread(job.generation.thumbnail, request.match_info["asset"])
            return web.Response(
                body=image, content_type="image/webp", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
            )
        except (OSError, ValueError):
            raise web.HTTPNotFound() from None

    @routes.post("/arisu/workbench/clear-audio-cache")
    async def clear_audio(request: web.Request) -> web.Response:
        try:
            value = await body(request)
            token = request.headers.get("X-Arisu-Owner", "")
            if set(value) != {"workflow", "node_id"} or not re.fullmatch("[A-Za-z0-9_-]{24,160}", token):
                raise ValueError
            workflow, node = value["workflow"], value["node_id"]
            if not isinstance(workflow, str) or not isinstance(node, str):
                raise TypeError
            with owner.lock:
                for job in owner.jobs.values():
                    if (audio := job.audio) and (job.workflow, job.node_id, job.owner_token) == (workflow, node, token):
                        audio.cache_results = False
                for director in (True, False):
                    owner.voices.clear(session=(workflow, node, token, director))
            return web.json_response({"cleared": True}, headers={"Cache-Control": "no-store"})
        except (TypeError, ValueError):
            return web.json_response({"error": "Invalid audio cache request."}, status=400)

    @routes.post("/arisu/workbench/jobs/{identifier}/{decision:approve|retry|review-audio|check-audio}")
    async def decide(request: web.Request) -> web.Response:
        try:
            job = owned(request, request.match_info["identifier"])
            if not job.generation or not job.owner_token:
                raise ValueError
        except ValueError:
            raise web.HTTPNotFound() from None
        try:
            action = request.match_info["decision"]
            value = await body(request)
            if action in ("review-audio", "check-audio"):
                result = await asyncio.to_thread(job.generation.review_audio, action, value)
            else:
                await asyncio.to_thread(job.generation.decide, action, value)
                result = {"accepted": True}
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        except AgentBusy as error:
            return web.json_response({"error": str(error)}, status=409)
        except (TypeError, ValueError, OSError):
            return web.json_response({"error": "Invalid review, voice description or call limit."}, status=400)

    @routes.get("/arisu/workbench/jobs/{identifier}")
    async def job_status(request: web.Request) -> web.Response:
        try:
            job = owned(request, request.match_info["identifier"])
            return web.json_response(await asyncio.to_thread(job.public), headers={"Cache-Control": "no-store"})
        except ValueError:
            raise web.HTTPNotFound() from None

    @routes.post("/arisu/workbench/release")
    async def release(request: web.Request) -> web.Response:
        try:
            value = await body(request)
            if "id" in value:
                owned(request, value["id"]).cancelled.set()
            elif isinstance(value.get("workflow"), str) and 1 <= len(value["workflow"]) <= 160:
                async with submissions:
                    token = request.headers.get("X-Arisu-Owner") or value.get("owner")
                    with owner.lock:
                        if any(
                            job.owner_token and job.workflow == value["workflow"] and token != job.owner_token
                            for job in owner.jobs.values()
                        ):
                            raise ValueError("Foreign workflow.")
                    await asyncio.to_thread(owner.release, value["workflow"])
            else:
                raise ValueError("workflow or job ID required")
            return web.json_response({"released": True})
        except (ValueError, TypeError, KeyError):
            return web.json_response({"error": "Invalid release request"}, status=400)
