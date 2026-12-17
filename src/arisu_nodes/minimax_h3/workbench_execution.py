"""Isolate authorized motion preparation and native writing from ordinary runs."""

from __future__ import annotations

import functools
import inspect
import json
import logging
import os
import threading
import time
import uuid
import weakref
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

import comfy.model_management
import execution
import folder_paths
import nodes

from ..common.core import contained_path
from ..common.media import MediaRef, revision_for, source_file, source_path
from .core import MAX_PROMPT_CHARS, MOTION_WINDOWS
from .workbench_context import context_inputs

logger = logging.getLogger(__name__)
_lock = threading.RLock()
_pending: Dict[str, Tuple[Any, Any]] = {}
_adapter = None


class NativeError(ValueError):
    """A failure with a safe, user-facing message."""


@dataclass
class _NativeCall:
    """An invocation private to one executor task, never a graph or history value."""

    prompt_id: str
    graph: Dict[str, Any]
    job: Any
    owner: Tuple[str, str]
    stage: str
    deadline: float
    invoke: Callable[[], str]
    finished: threading.Event = field(default_factory=threading.Event)
    started: bool = False
    error: str = ""
    answer: str = ""

    def check(self):
        if self.job.cancelled.is_set():
            raise NativeError("Local generation cancelled.")
        if time.monotonic() >= self.deadline:
            raise NativeError("Local generation timed out.")
        if self.owner != (self.job.id, self.job.node_id):
            raise NativeError("Local generation authorization expired.")


_native_pending: Dict[str, _NativeCall] = {}
_native_running: Dict[str, _NativeCall] = {}
_native_active: ContextVar[Optional[str]] = ContextVar("arisu_native_call", default=None)


def run_native(node_id: Optional[str]) -> bool:
    """Consume an executor-local capability. No serialized input can enable this branch."""
    identifier = _native_active.get()
    if identifier is None:
        return False
    with _lock:
        call = _native_running.get(identifier)
        if call is None or call.started or node_id != call.prompt_id:
            raise NativeError("Local generation authorization expired.")
        call.started = True
    try:
        call.check()
        call.job.phase = call.stage
        answer = call.invoke()
        call.check()
        call.answer = answer
        return True
    except comfy.model_management.InterruptProcessingException:
        if time.monotonic() < call.deadline:
            call.job.cancelled.set()
        raise
    except NativeError as error:
        call.error = str(error)
    except Exception:  # noqa: BLE001 - keep private task data out of ComfyUI history
        call.error = "ComfyUI could not generate text with this local selection."
    # Do not expose underlying exceptions, model inputs or output via ComfyUI history.
    raise NativeError(call.error)


def private_graph(node_id: str, *, preparation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Keep creative text, selections and metadata out of the queued Workbench node."""
    inputs: Dict[str, Any] = {
        "agent": "native" if preparation is None else "codex",
        "skill": "",
        "context_length": "22",
        "audio_context_length": 0,
        "reference_notes": "{}",
        "trigger_words": "",
        "requirements": "",
        "finalized_prompt": "",
    }
    if preparation is not None:
        inputs.update({name: preparation[name] for name in ("context_latent", "vae", "prepare_job")})
    return {node_id: {"class_type": "ArisuMiniMaxH3PromptWorkbench", "inputs": inputs}}


def queue_native(server: Any, job: Any, stage: str, deadline: float, invoke: Callable[[], str]) -> str:
    """Run a single approved interaction on ComfyUI's queue and drain it before returning."""
    install()
    queue = server.prompt_queue
    snapshot = getattr(queue, "get_current_queue_volatile", None) or queue.get_current_queue
    prompt_id = str(uuid.uuid4())
    graph = private_graph(prompt_id)
    call = _NativeCall(prompt_id, graph, job, (job.id, job.node_id), stage, deadline, invoke)
    call.check()
    previous = job.phase
    job.phase = "queued"
    with _lock:
        _native_pending[prompt_id] = call
    try:
        number = server.number
        server.number += 1
        queue.put((number, prompt_id, graph, {}, [prompt_id], {}))
        stopping = False
        while True:
            running, pending = snapshot()
            if not any(entry[1] == prompt_id for entry in running + pending):
                break
            if not stopping and (job.cancelled.is_set() or time.monotonic() >= deadline):
                stopping = True
                # The worker can claim the item between the snapshot and deletion.
                if not queue.delete_queue_item(lambda entry: entry[1] == prompt_id):
                    interrupt = getattr(queue, "interrupt_if_running", None)
                    if callable(interrupt):
                        interrupt(prompt_id)
            time.sleep(0.05)
        call.check()
        if call.error or not call.answer:
            raise NativeError(call.error or "Local generation did not complete. Check the ComfyUI queue.")
        return call.answer
    except NativeError:
        raise
    except Exception:  # noqa: BLE001 - queue exceptions may include another job
        raise NativeError("ComfyUI could not schedule or monitor the local job.") from None
    finally:
        # A queue callback can fail even after the worker has claimed the item.
        # Revoke unclaimed work, or wait until the executor has dropped all references.
        with _lock:
            claimed = _native_pending.pop(prompt_id, None) is None
        if claimed:
            call.finished.wait()
        job.phase = previous


class _IsolatedExecutor:
    """Give one execution private caches while the host retains scheduling and result state."""

    __slots__ = ("_executor", "caches")

    def __init__(self, executor: Any):
        self._executor = executor
        self.caches = execution.CacheSet(cache_type=executor.cache_type, cache_args=executor.cache_args)
        if executor.cache_type == execution.CacheType.RAM_PRESSURE:
            # ComfyUI may retain this callback until the last concurrent run ends.
            # Keep pressure relief available without keeping a finished motion cache alive.
            release_motion = weakref.WeakMethod(self.caches.outputs.ram_release)
            release_video = executor.caches.outputs.ram_release

            def release(target: int, free_active: bool = False, min_entry_size: int = 0) -> int:
                motion = release_motion()
                freed = motion(target, free_active=free_active, min_entry_size=min_entry_size) if motion is not None else 0
                return freed + release_video(target, free_active=free_active, min_entry_size=min_entry_size)

            self.caches.outputs.ram_release = release

    def __getattr__(self, name: str) -> Any:
        return getattr(self._executor, name)

    def __setattr__(self, name: str, value: Any):
        if name in self.__slots__:
            object.__setattr__(self, name, value)
        else:
            # Before PromptRun, execute_async wrote the queue result directly on the executor.
            setattr(self._executor, name, value)


def check_executor():
    """Check compatibility without installing a hook during local discovery."""
    with _lock:
        current = getattr(execution.PromptExecutor, "execute_async", None)
        if _adapter is not None and current is _adapter:
            return
        if _adapter is not None or not inspect.iscoroutinefunction(current):
            raise ValueError("Workbench cache isolation is unavailable with this executor")
        if not {"self", "prompt", "prompt_id", "extra_data", "execute_outputs"}.issubset(inspect.signature(current).parameters):
            raise ValueError("Workbench cache isolation requires a compatible ComfyUI executor")


def install():
    """Install once, failing closed when the executor interface is incompatible."""
    global _adapter
    with _lock:
        check_executor()
        current = execution.PromptExecutor.execute_async
        if current is _adapter:
            return

        @functools.wraps(current)
        async def isolated(self: Any, prompt: Any, prompt_id: str, extra_data: Any = None, execute_outputs: Any = None) -> Any:
            with _lock:
                registration = _pending.pop(prompt_id, None)
                native = _native_pending.pop(prompt_id, None)
            if registration is None and native is None:
                return await current(self, prompt, prompt_id, extra_data or {}, execute_outputs or [])
            try:
                if native is not None:
                    native.check()
                    if prompt is not native.graph or prompt != private_graph(prompt_id) or execute_outputs != [prompt_id] or extra_data:
                        raise NativeError("Local generation authorization expired.")
                    # Keep only an opaque ID in any context inherited by host callbacks.
                    with _lock:
                        _native_running[prompt_id] = native
                    token = _native_active.set(prompt_id)
                    try:
                        run = await current(_IsolatedExecutor(self), prompt, prompt_id, {}, execute_outputs)
                        completed = run if run is not None else self
                        if not completed.success:
                            native.answer = ""
                            if time.monotonic() < native.deadline and any(
                                event == "execution_interrupted" for event, _ in completed.status_messages
                            ):
                                native.job.cancelled.set()
                        return run
                    finally:
                        _native_active.reset(token)
                        with _lock:
                            _native_running.pop(prompt_id, None)
                job, approved = registration
                job.check_preparation_time()
                if prompt is not approved or execute_outputs != [job.node_id]:
                    raise ValueError("Workbench motion preparation authorization expired")
                if job.cpu_context and not job.director and "context_latent" in prompt[job.node_id]["inputs"]:
                    prompt = _pin_motion_source(job, prompt)
                return await current(_IsolatedExecutor(self), prompt, prompt_id, extra_data or {}, execute_outputs)
            except Exception as failure:
                if native is not None:
                    native.answer = ""
                    native.error = str(failure) if isinstance(failure, NativeError) else "ComfyUI could not run this local generation."
                    node_id, reason = prompt_id, native.error
                else:
                    logger.exception("Workbench isolated preparation failed")
                    job.error = "Motion preparation failed; check the server logs."
                    job.prepared.set()
                    node_id, reason = job.node_id, job.error
                client_id = (extra_data or {}).get("client_id")
                run = execution.PromptRun(prompt_id, client_id) if hasattr(execution, "PromptRun") else self
                run.success = False
                run.history_result = {"outputs": {}, "meta": {}}
                run.status_messages = []
                error = {
                    "prompt_id": prompt_id,
                    "node_id": node_id,
                    "node_type": "ArisuMiniMaxH3PromptWorkbench",
                    "executed": [],
                    "exception_message": reason,
                    "exception_type": "RuntimeError",
                    "traceback": [],
                    "current_inputs": {},
                    "current_outputs": [],
                }
                if run is self:
                    self.server.client_id = client_id
                    self.add_message("execution_error", error, broadcast=False)
                    return None
                self.add_message(run, "execution_error", error, broadcast=False)
                return run
            finally:
                if native is not None:
                    native.finished.set()

        _adapter = isolated
        execution.PromptExecutor.execute_async = isolated


def register(prompt_id: str, job: Any, graph: Any):
    """Authorize an exact server-owned graph before placing it on the queue."""
    install()
    with _lock:
        _pending[prompt_id] = (job, graph)


def discard(prompt_id: str):
    """Forget a cancelled or finished queued capability."""
    with _lock:
        _pending.pop(prompt_id, None)


def _source_node(job: Any, name: str) -> str:
    """Follow validated reroutes to the loader that supplies a preparation input."""
    source = job.graph[job.node_id]["inputs"][name][0]
    while job.graph[source]["class_type"] == "Reroute":
        source = next(iter(job.graph[source]["inputs"].values()))[0]
    return source


def _pin_motion_source(job: Any, graph: Dict[str, Any]) -> Dict[str, Any]:
    """Run the connected Load Latent on the exact contained file whose revision we captured."""
    job.motion_source = None
    source = _source_node(job, "context_latent")
    entry = graph[source]
    if entry["class_type"] != "MiniMaxH3MotionContextLoadLatent":
        raise ValueError("unsupported motion context loader")
    index = context_inputs(graph, source, job.roots, ("clip_index",)).get("clip_index", 0)
    identify = getattr(nodes.NODE_CLASS_MAPPINGS[entry["class_type"]], "IS_CHANGED", None)
    if int(index) <= 0 or not callable(identify):
        return graph
    options = {"clip_index": index, **context_inputs(graph, source, job.roots, ("latent_path", "folder", "stock_format"))}
    folder = options.get("folder", "output")
    if folder not in ("input", "output"):
        raise ValueError("unsupported motion context folder")
    root = Path(job.roots[folder])
    canonical_root = root.resolve()
    path = Path(options["latent_path"].strip().strip('"').strip("'"))
    # Load Latent accepts exact files, including absolute names inside its selected built-in root.
    if path.is_absolute():
        path = path.relative_to(root) if path.is_relative_to(root) else path.relative_to(canonical_root)
    contained_path(str(root), str(path), allow_empty=True)

    # Motion Context 0.8 identifies the file it actually selected as path:mtime_ns:owned[:stock].
    # The loader owns default folders, numbered/legacy slots and ties. Other fingerprint formats
    # can still supply their usual frames, but cannot establish the provenance of a prompt.
    try:
        fingerprint = identify(**options)
    except (OSError, TypeError, ValueError):
        return graph
    suffix = ":owned:stock" if options.get("stock_format") else ":owned"
    if not isinstance(fingerprint, str) or not fingerprint.endswith(suffix):
        return graph
    filename, separator, modified = fingerprint.removesuffix(suffix).rpartition(":")
    if not separator or not modified.isdecimal() or not Path(filename).is_absolute():
        return graph
    resolved = source_path(job.roots, folder, Path(filename).relative_to(canonical_root).as_posix())
    relative = Path(resolved).relative_to(canonical_root).as_posix()
    info = os.stat(resolved)
    revision = revision_for(info)
    if info.st_mtime_ns == int(modified):
        job.motion_source = MediaRef(folder, relative, revision)
    # Only the already-authorized private graph gets this concrete filename. A later file in the
    # same numbered slot cannot change the loader's choice between fingerprinting and execution.
    inputs = {**entry["inputs"], **options, "latent_path": relative}
    return {**graph, source: {**entry, "inputs": inputs, "is_changed": [revision]}}


def motion_metadata(job: Any) -> Tuple[Optional[str], int]:
    """Read the matched predecessor's optional prompt and trimmed head length."""
    if job.motion_source is None:
        return None, 0
    previous_head = 0
    try:
        # Read the bounded header through a verified descriptor. A slot replaced since the
        # loader ran can still contribute its already-loaded pictures, but never another text.
        with source_file(job.roots, job.motion_source) as handle:
            size = int.from_bytes(handle.read(8), "little")
            if not 0 < size <= 1024 * 1024:
                return None, 0
            raw = handle.read(size)
            if len(raw) != size or revision_for(os.fstat(handle.fileno())) != job.motion_source.revision:
                return None, 0
        header = json.loads(raw.decode("utf-8"))
        labels = header.get("__metadata__") if isinstance(header, dict) else None
        if not isinstance(labels, dict):
            return None, 0
        if labels.get("pin_frames") in MOTION_WINDOWS:
            previous_head = int(labels["pin_frames"])
        value = labels.get("prompt")
        if isinstance(value, str) and len(value) <= MAX_PROMPT_CHARS and value.strip() and "\x00" not in value:
            value.encode("utf-8")  # JSON can contain escaped, unpaired surrogate code points.
            return value, previous_head
    except (OSError, ValueError, RecursionError):
        pass
    return None, previous_head


def vae_identity(job: Any) -> str:
    """Identify installed VAE weights without loading a model or touching GPU state."""
    source = _source_node(job, "vae")
    selection = context_inputs(job.graph, source, job.roots, ("vae_name",))["vae_name"]
    if selection not in folder_paths.get_filename_list("vae"):
        raise ValueError("select an installed video VAE")
    model_path = Path(folder_paths.get_full_path_or_raise("vae", selection))
    stat = model_path.stat()
    return repr((selection, str(model_path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
