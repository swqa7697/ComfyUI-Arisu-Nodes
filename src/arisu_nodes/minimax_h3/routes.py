"""Resource browsing, bounded probes, and range-capable original/proxy playback."""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import stat
import threading
from dataclasses import replace
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, Optional

import folder_paths
from aiohttp import web

from ..common.core import (
    PREVIEW_CONTENT_TYPE,
    browse_directory,
    contained_path,
    expand_save_prefix,
    image_content_type,
    is_animated_image,
    relative_path,
)
from ..common.media import StaleResource, UnsupportedMedia, source_path
from ..common.paths import image_roots, select_root
from .core import Resource, canvas_from_megapixels, media_kind
from .director_media import director_video_path
from .media import metadata, poster
from .proxies import ProxyBusy, ProxyJob, ProxyManager

logger = logging.getLogger(__name__)
HEADERS = {"X-Content-Type-Options": "nosniff"}
_PROBE_GUARD = threading.BoundedSemaphore(2)
# Admission waits are bounded by this queue depth and deadline, not by client disconnects: aiohttp keeps a handler
# running after a browser drops an <img> request, so an abandoned poster still holds its place until it times out.
_MAX_WAITERS = 32
_WAIT_DEADLINE = 30.0
_POLL_INTERVAL = 0.05
_waiting = 0


def roots() -> Dict[str, str]:
    """Resolve the shared administrator-owned root snapshot."""
    return image_roots(folder_paths.get_input_directory(), folder_paths.get_output_directory())


def candidate(path: str) -> bool:
    """Use the same extension policy as metadata validation and media workers."""
    return media_kind(path) is not None


def resource(query: Any) -> Resource:
    """Parse only relative browser locations, never physical base directories."""
    root, path = query.get("root", "input"), relative_path(query.get("path", ""))
    kind = media_kind(path)
    if not isinstance(root, str) or kind is None:
        raise UnsupportedMedia("unsupported resource type")
    # A provisional kind: metadata settles video against audio once the container is read.
    return Resource("request", "image" if kind == "image" else "video", root, path)


async def admit():
    """Wait for a worker slot; a browser's parallel poster loads queue up instead of failing, within the bounds above."""
    global _waiting
    if _PROBE_GUARD.acquire(blocking=False):
        return
    if _waiting >= _MAX_WAITERS:
        raise ProxyBusy("resource workers are busy")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _WAIT_DEADLINE
    _waiting += 1
    try:
        while not _PROBE_GUARD.acquire(blocking=False):
            if loop.time() >= deadline:
                raise ProxyBusy("resource workers are busy")
            await asyncio.sleep(_POLL_INTERVAL)
    finally:
        _waiting -= 1


async def bounded(function: Callable[..., Any], *args: Any) -> Any:
    """Retain admission until the actual blocking work finishes after cancellation."""
    await admit()

    def work() -> Any:
        try:
            return function(*args)
        finally:
            _PROBE_GUARD.release()

    task = asyncio.create_task(asyncio.to_thread(work))

    def observed(done: asyncio.Task[Any]):
        if not done.cancelled():
            done.exception()

    task.add_done_callback(observed)
    return await asyncio.shield(task)


def listing(root: str, path: str, tree: bool) -> Dict[str, Any]:
    """List contained candidates, with the same roots/ancestors as image Browse."""
    allowed = roots()
    base = select_root(allowed, root)
    absolute = contained_path(base, path, allow_empty=True)
    result = browse_directory(absolute, base, tree)
    directory = contained_path(base, result.path, allow_empty=True)
    files = []
    for name in sorted(os.listdir(directory), key=str.casefold):
        relative = "/".join(part for part in (result.path, name) if part)
        try:
            full = source_path(allowed, root, relative)
            if not candidate(name) or (image_content_type(name) and is_animated_image(full)):
                continue
            files.append(name)
        except (OSError, ValueError):
            continue
    return {
        "root": root,
        "path": result.path,
        "parent": result.parent,
        "dirs": list(result.dirs),
        "files": files,
        "kinds": {name: media_kind(name) for name in files},
        "ancestors": [{"path": level.path, "dirs": list(level.dirs)} for level in result.ancestors],
        "roots": [{"id": key, "label": key} for key in allowed],
    }


def director_project(output_root: str, project: str, aspect_ratio: str, megapixels: str) -> str:
    """Resolve one take's project against the film canvas and the current server time before queueing both savers."""
    budget = float(megapixels)
    if not 0.1 <= budget <= 16:
        raise ValueError("megapixels must be between 0.1 and 16")
    width, height = canvas_from_megapixels(aspect_ratio, budget)
    resolved = expand_save_prefix(project, width, height, datetime.now()) if project.strip() else ""
    contained_path(output_root, f"{resolved}/director" if resolved else "arisu_director")
    return resolved


def director_take(output_root: str, take: str, video: str, project: str = "", latent: Optional[str] = None) -> Dict[str, bool]:
    """Check the saved video and the exact latent named by its receipt. Older clients infer the latent from the video name."""
    directory = os.path.dirname(director_video_path(take, video, project))
    motion_latent = "clip_00001.safetensors"
    default_latent = "clip.arisu/latent.safetensors" if video == "clip.mp4" else motion_latent
    if latent is None:
        latent = default_latent
    elif latent not in (motion_latent, default_latent):
        raise ValueError("invalid Director latent location")
    available: Dict[str, bool] = {}
    for kind, filename in (("video", video), ("latent", latent)):
        path = contained_path(output_root, f"{directory}/{filename}")
        try:
            info = os.stat(path)
        except FileNotFoundError:
            break
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            break
        available[kind] = True
    return available


class ProxyResponse(web.FileResponse):
    """Pin a ready proxy until FileResponse has finished streaming its ranges."""

    def __init__(self, manager: ProxyManager, handle: str, job: ProxyJob):
        self.manager, self.handle, self.job = manager, handle, job
        job.streams += 1
        super().__init__(job.path, headers={**HEADERS, "Content-Type": "video/webm" if job.item.kind == "video" else "audio/webm"})

    async def prepare(self, request: web.Request) -> Any:
        try:
            self.manager.get(self.handle)
            return await super().prepare(request)
        finally:
            self.job.streams -= 1


def register_routes(routes: web.RouteTableDef, app: Optional[web.Application] = None):
    """Register separate media routes, leaving existing image routes unchanged."""
    manager: Optional[ProxyManager] = None

    def proxies() -> ProxyManager:
        nonlocal manager
        if manager is None:
            manager = ProxyManager(roots(), folder_paths.get_temp_directory())
        return manager

    async def cleanup(application: web.Application):
        if manager:
            await manager.close()

    if app is not None:
        app.on_cleanup.append(cleanup)

    def route(method: str, path: str) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
        def decorate(handler: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
            async def guarded(request: web.Request) -> web.StreamResponse:
                try:
                    return await handler(request)
                except web.HTTPException:
                    raise
                except (KeyError, FileNotFoundError, NotADirectoryError):
                    status, error = 404, "resource not found"
                except StaleResource:
                    status, error = 409, "source changed; rerun or reselect the resource"
                except UnsupportedMedia:
                    status, error = 415, "unsupported, external, or incomplete media"
                except ProxyBusy:
                    status, error = 429, "resource work is busy; retry shortly"
                except PermissionError:
                    status, error = 403, "resource cannot be read"
                except (ValueError, TypeError, UnicodeError):
                    logger.warning("invalid resource request", exc_info=True)
                    status, error = 400, "invalid resource location or selection"
                except Exception:
                    logger.exception("resource request failed")
                    status, error = 500, "resource request failed; see the server log"
                return web.json_response({"error": error}, status=status, headers=HEADERS)

            routes.route(method, "/arisu/resources" + path)(guarded)
            return handler

        return decorate

    @route("GET", "/director-project")
    async def resolve_director_project(request: web.Request) -> web.Response:
        query = request.query
        project = await bounded(
            director_project,
            folder_paths.get_output_directory(),
            query.get("project", ""),
            query.get("aspect_ratio", ""),
            query.get("megapixels", ""),
        )
        return web.json_response({"project": project}, headers={**HEADERS, "Cache-Control": "no-store"})

    @route("GET", "/director-take")
    async def inspect_director_take(request: web.Request) -> web.Response:
        query = request.query
        result = await bounded(
            director_take,
            folder_paths.get_output_directory(),
            query.get("take", ""),
            query.get("video", ""),
            query.get("project", ""),
            query.get("latent"),
        )
        return web.json_response(result, headers={**HEADERS, "Cache-Control": "no-store"})

    @route("GET", "/browse")
    async def browse(request: web.Request) -> web.Response:
        data = await bounded(
            listing,
            request.query.get("root", "input"),
            relative_path(request.query.get("path", ""), True),
            request.query.get("tree", "1") != "0",
        )
        return web.json_response(data, headers=HEADERS)

    @route("GET", "/metadata")
    async def probe(request: web.Request) -> web.Response:
        info = await bounded(metadata, roots(), resource(request.query))
        return web.json_response(info, headers=HEADERS)

    @route("GET", "/view")
    async def view(request: web.Request) -> web.StreamResponse:
        item = resource(request.query)
        # Images remain verbatim streams. Media must additionally be finite and self-contained.
        if item.kind != "image":
            await bounded(metadata, roots(), item)
        path = await bounded(source_path, roots(), item.root, item.path)
        mime = image_content_type(item.path) or mimetypes.guess_type(item.path, strict=False)[0] or "application/octet-stream"
        return web.FileResponse(path, headers={**HEADERS, "Content-Type": mime})

    @route("GET", "/poster")
    async def still(request: web.Request) -> web.Response:
        # A static frame at the saved clip start; images use /arisu/view and audio has no picture.
        item = resource(request.query)
        body = await bounded(poster, roots(), item, float(request.query.get("at", "0")), int(request.query.get("max", "256")))
        return web.Response(body=body, headers={**HEADERS, "Content-Type": PREVIEW_CONTENT_TYPE})

    @route("POST", "/proxy")
    async def create(request: web.Request) -> web.Response:
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        if request.content_length and request.content_length > 1024 * 1024:
            raise web.HTTPRequestEntityTooLarge(max_size=1024 * 1024, actual_size=request.content_length)
        body = bytearray()
        async for chunk in request.content.iter_chunked(65536):
            body.extend(chunk)
            if len(body) > 1024 * 1024:
                raise web.HTTPRequestEntityTooLarge(max_size=1024 * 1024, actual_size=len(body))
        data = json.loads(body)
        if not isinstance(data, dict) or set(data) != {"root", "path", "revision"} or not isinstance(data["revision"], str):
            raise ValueError("invalid proxy request")
        item = replace(resource(data), revision=data["revision"])
        info = await bounded(metadata, roots(), item)
        if info["kind"] == "image":
            raise UnsupportedMedia("images do not need playback proxies")
        item = replace(item, kind=info["kind"])
        handle = await proxies().start(item, info["duration"])
        return web.json_response({"id": handle}, status=202, headers=HEADERS)

    @route("GET", "/proxy/{id}")
    async def status(request: web.Request) -> web.Response:
        handle = request.match_info["id"]
        job = await bounded(proxies().get, handle)
        return web.json_response(
            {
                "state": job.state,
                "progress": job.progress,
                "error": job.error,
                "url": f"/arisu/resources/proxy/{handle}/view" if job.state == "ready" else None,
            },
            headers=HEADERS,
        )

    @route("GET", "/proxy/{id}/view")
    async def playback(request: web.Request) -> web.StreamResponse:
        handle = request.match_info["id"]
        job = await bounded(proxies().get, handle)
        if job.state != "ready":
            raise web.HTTPConflict(text="playback is not ready")
        return ProxyResponse(proxies(), handle, job)

    @route("DELETE", "/proxy/{id}")
    async def release(request: web.Request) -> web.Response:
        await proxies().release(request.match_info["id"])
        return web.json_response({"released": True}, headers=HEADERS)
