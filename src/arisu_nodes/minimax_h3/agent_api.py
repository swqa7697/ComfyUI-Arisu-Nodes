"""One cancellable, bounded Chat Completions interaction per explicit dispatch."""

from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import json
import socket
import threading
import time
from typing import Any, Dict, List, Optional

import aiohttp
from PIL import Image

from .agent_activity import ApiActivity
from .agent_backends import GenerationRequest, GenerationResult
from .agent_budget import InputBudgetExceeded
from .core import h3_json
from .proxy_worker import LimitedOutput
from .workbench_images import IMAGE_LIMIT

JSON_LIMIT = 2 * 1024 * 1024
# SSE repeats completion metadata per delta. This allows 131,072 events
# averaging 512 bytes, without buffering the stream or enlarging answers.
STREAM_LIMIT = 64 * 1024 * 1024
EVENT_LIMIT = 512 * 1024
OUTPUT_LIMIT = 512 * 1024
EVENT_TOO_LARGE = f"An API stream event exceeds the Workbench limit of {EVENT_LIMIT // 1024} KiB."
HTTP_ERRORS = {
    400: "The endpoint rejected the model or request settings.",
    401: "Authentication failed. Check the configured API key.",
    403: "Permission denied by the API.",
    404: "The endpoint or model was not found.",
    413: "The API rejected the request size.",
    429: "The API rate limit was reached.",
}


class _PublicResolver(aiohttp.ThreadedResolver):
    """Check the actual socket addresses returned to the connector, including IPv6."""

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> List[Any]:
        rows = await super().resolve(host, port, family)
        for row in rows:
            address = ipaddress.ip_address(row["host"])
            if not address.is_global or address.is_multicast or address.is_reserved or getattr(address, "ipv4_mapped", None):
                raise OSError("Unsupported network destination")
        return rows


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def payload(profile: Dict[str, Any], request: GenerationRequest) -> bytes:
    """Create exactly the reviewed body. Enforce encoded and unencoded size limits."""
    limits = profile["capabilities"]
    options = profile["generation"]
    budget = limits["max_request_bytes"]
    content = [{"type": "text", "text": request.text}]
    data = {
        "model": profile["model"],
        "messages": [{"role": "system", "content": request.system}, {"role": "user", "content": content}],
        options["max_tokens_field"]: options["output_tokens"],
        **{key: options[key] for key in ("reasoning_effort", "temperature", "top_p", "seed", "stream") if key in options},
    }
    mode = options["structured_output"]
    if request.schema is not None and mode != "fenced_json":
        data["response_format"] = {"type": mode}
        if mode == "json_schema":
            data["response_format"]["json_schema"] = {"name": request.stage, "strict": True, "schema": request.schema}
    remaining = budget - len(_encode(data))
    for path in request.images:
        if "image/webp" in limits["image_types"]:
            mime = "image/webp"
            image = path.read_bytes()
        else:
            mime = "image/png"
            stream = io.BytesIO()
            with Image.open(path, formats=["WEBP"]) as staged:
                staged.info.clear()
                staged.save(LimitedOutput(stream, min(IMAGE_LIMIT, max(0, remaining))), format="PNG")
            image = stream.getvalue()
        if 4 * ((len(image) + 2) // 3) > remaining:
            raise InputBudgetExceeded("The encoded request exceeds the profile byte limit. Reduce visual samples or change profiles.")
        url = "data:" + mime + ";base64," + base64.b64encode(image).decode("ascii")
        block = {"type": "image_url", "image_url": {"url": url}}
        content.append(block)
        remaining -= 1 + len(_encode(block))
    if remaining < 0:
        raise InputBudgetExceeded("The encoded request exceeds the profile byte limit.")
    return _encode(data)


class InvalidResponse(ValueError):
    """A safe transport diagnostic with only optional reported token counts."""

    usage: Optional[Dict[str, int]] = None


class Refusal(InvalidResponse):
    """The service explicitly declined this task."""


class OutputTokenLimit(InvalidResponse):
    """The provider finished the request but ran out of tokens for the answer."""


def _object(raw: bytes) -> Dict[str, Any]:
    try:
        value = h3_json(raw.decode("utf-8"))
        if isinstance(value, dict):
            return value
    except ValueError:
        pass
    raise InvalidResponse("The API returned malformed JSON or invalid UTF-8.")


class _Answer:
    """Keep one assistant answer separate from progress, reasoning and usage."""

    def __init__(self, activity: Optional[ApiActivity], test_timeout: Optional[int]):
        self.activity = activity
        self.test_timeout = test_timeout
        self.test_deadline = float("inf")
        self.content = bytearray()
        self.finish_reason: Optional[str] = None
        self.usage = None

    def progress(self):
        """Start the profile test timer at headers and renew it only on model output."""
        if self.test_timeout is not None:
            self.test_deadline = time.monotonic() + self.test_timeout

    def accept(self, value: Dict[str, Any], stream: bool):
        if "error" in value:
            raise InvalidResponse("The API reported an error.")
        usage = value.get("usage")
        if isinstance(usage, dict):
            counts = {key: usage.get(key) for key in ("prompt_tokens", "completion_tokens")}
            if all(type(n) is int and 0 <= n <= 10**9 for n in counts.values()):
                self.usage = counts
        choices = value.get("choices")
        if stream and choices == [] and isinstance(usage, dict):
            return
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise InvalidResponse("Expected exactly one assistant answer.")
        choice = choices[0]
        finish = choice.get("finish_reason")
        message = choice.get("delta" if stream else "message")
        finish_event = (
            stream and finish is not None and choice.keys() <= {"index", "delta", "finish_reason", "native_finish_reason", "logprobs"}
        )
        # A standalone finish event may omit delta or send null instead of {}.
        # Never discard a message or a tool request masquerading as a finish event.
        if finish_event and message is None:
            message = {}
        if choice.get("index", 0) != 0 or not isinstance(message, dict):
            raise InvalidResponse("Invalid assistant response.")
        role = message.get("role")
        if role != "assistant" and not (stream and role is None):
            raise InvalidResponse("Invalid assistant response.")
        if any(message.get(key) for key in ("tool_calls", "function_call", "audio", "tool_call_id")):
            raise InvalidResponse("The API attempted an unsupported tool or audio response.")
        if message.get("refusal") or finish == "content_filter":
            raise Refusal("The API declined the request.")
        text = message.get("content")
        if self.finish_reason is not None:
            # A gateway can repeat an empty finish before usage and [DONE].
            if finish_event and finish == self.finish_reason and message.keys() <= {"role", "content"} and text in (None, ""):
                return
            raise InvalidResponse("The API sent additional output or a conflicting finish event after the answer ended.")
        if text is not None:
            if not isinstance(text, str):
                raise InvalidResponse("Expected assistant text.")
            encoded = text.encode("utf-8")
            if len(self.content) + len(encoded) > OUTPUT_LIMIT:
                raise InvalidResponse(
                    f"The assistant answer exceeds the Workbench limit of {OUTPUT_LIMIT // 1024} KiB. Request a shorter answer."
                )
            self.content.extend(encoded)
        if finish not in (None, "stop", "length"):
            raise InvalidResponse("The API did not confirm normal completion.")
        self.finish_reason = finish
        reasoning = message.get("reasoning_content")
        if text or (isinstance(reasoning, str) and reasoning):
            self.progress()
        if self.activity:
            self.activity.add("analysis", reasoning)
            self.activity.add("agent", text)

    def result(self) -> GenerationResult:
        # Wait for any trailing usage and the stream completion marker before reporting truncation.
        if self.finish_reason == "length":
            raise OutputTokenLimit(
                "The API reached its output token limit. Reasoning can use this budget. "
                "Increase Requested tokens or lower Reasoning effort in the profile, then start a new generation."
            )
        text = self.content.decode("utf-8")
        if self.finish_reason != "stop":
            raise InvalidResponse("The API did not confirm normal completion.")
        if not text.strip():
            raise InvalidResponse("The API returned no answer text.")
        return GenerationResult(text, self.usage)


async def _response(response: aiohttp.ClientResponse, stream: bool, listing: bool, answer: _Answer) -> Any:
    """Read complete JSON or SSE events without treating a socket close as success."""
    if response.status != 200:
        if 300 <= response.status < 400:
            raise InvalidResponse("API redirects are disabled.")
        message = HTTP_ERRORS.get(response.status, "The API is unavailable or rejected the request.")
        raise InvalidResponse(f"HTTP {response.status}. {message}")
    buffer = bytearray()
    event = bytearray()
    limit = STREAM_LIMIT if stream else JSON_LIMIT
    size = 0
    async for chunk in response.content.iter_chunked(16384):
        size += len(chunk)
        if size > limit:
            maximum = f"the Workbench limit of {limit // (1024 * 1024)} MiB"
            if listing:
                raise InvalidResponse(f"The model list exceeds {maximum}. Enter the model ID manually.")
            if stream:
                raise InvalidResponse(
                    f"The API stream exceeds {maximum} including event metadata. "
                    "Turn off Stream responses or lower Reasoning effort, then start a new generation."
                )
            raise InvalidResponse(
                f"The API JSON response exceeds {maximum}. Lower Reasoning effort or request a shorter answer, then start a new generation."
            )
        buffer.extend(chunk)
        if not stream:
            continue
        # Consume each complete line once, retaining just the unfinished tail.
        start = 0
        while (end := buffer.find(b"\n", start)) >= 0:
            line = buffer[start:end].removesuffix(b"\r")
            start = end + 1
            if line.startswith(b"data:"):
                event.extend(line[5:].lstrip(b" ") + b"\n")
                if len(event) > EVENT_LIMIT:
                    raise InvalidResponse(EVENT_TOO_LARGE)
            elif not line and event:
                if event.strip() == b"[DONE]":
                    return answer.result()
                answer.accept(_object(bytes(event)), True)
                event.clear()
        del buffer[:start]
        if len(buffer) > EVENT_LIMIT:
            raise InvalidResponse(EVENT_TOO_LARGE)
    if stream:
        raise InvalidResponse("The API stream ended without a completion marker.")
    value = _object(bytes(buffer))
    if listing:
        models = value.get("data")
        if not isinstance(models, list):
            raise InvalidResponse("Model listing is unavailable. Enter the model ID manually.")
        return [
            row["id"]
            for row in models[:2048]
            if isinstance(row, dict) and isinstance(row.get("id"), str) and 0 < len(row["id"]) <= 256 and row["id"].isprintable()
        ]
    answer.accept(value, False)
    return answer.result()


async def _send(profile: Dict[str, Any], key: str, data: Optional[bytes], deadline: float, answer: _Answer) -> Any:
    listing = data is None
    path = profile["models_path" if listing else "chat_path"]
    if not path:
        raise ValueError("Set a models path to list suggestions.")
    url = profile["base_url"] + "/" + path
    headers = {"Accept-Encoding": "identity"}
    if not listing:
        headers["Content-Type"] = "application/json"
    auth = profile["auth"]
    if auth["mode"] == "bearer":
        headers["Authorization"] = "Bearer " + key
    elif auth["mode"] == "header":
        headers[auth["header"]] = key
    stream = not listing and profile["generation"]["stream"]
    seconds = profile["generation"]["timeout_seconds"]
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise asyncio.TimeoutError
    # Each socket read renews the stream's idle timer, never the job deadline.
    timeout = aiohttp.ClientTimeout(
        total=remaining if stream else min(seconds, remaining),
        connect=min(15, seconds, remaining),
        sock_read=seconds if stream else None,
    )
    connector = aiohttp.TCPConnector(resolver=_PublicResolver(), force_close=True)
    async with (
        aiohttp.ClientSession(connector=connector, timeout=timeout, auto_decompress=False, trust_env=False) as session,
        # Bound the upload and wait for headers. The socket read timer starts after the upload.
        await asyncio.wait_for(
            session.request("GET" if listing else "POST", url, data=data, headers=headers, allow_redirects=False),
            timeout=seconds,
        ) as response,
    ):
        answer.progress()
        try:
            result = await _response(response, stream, listing, answer)
        except InvalidResponse as error:
            # Report charges supplied with a refusal or a truncated reply, never its partial text.
            error.usage = answer.usage
            raise
        # An upstream service may accidentally echo credentials in an otherwise valid reply.
        if key and any(key in item for item in (result if listing else [result.text])):
            raise InvalidResponse("The API response contains private credential data.")
        return result


async def exchange(
    profile: Dict[str, Any],
    key: str,
    data: Optional[bytes],
    deadline: float,
    cancelled: threading.Event,
    activity: Optional[ApiActivity] = None,
    *,
    profile_test: bool = False,
) -> Any:
    """Cancel only the active exchange and drain its connection before returning."""
    if cancelled.is_set():
        raise ValueError("Generation cancelled.")
    generation = profile["generation"]
    answer = _Answer(activity, generation["timeout_seconds"] if profile_test and generation["stream"] else None)
    task = asyncio.create_task(_send(profile, key, data, deadline, answer))
    try:
        while not task.done() and not cancelled.is_set():
            now = time.monotonic()
            if now >= deadline:
                raise asyncio.TimeoutError
            if now >= answer.test_deadline:
                raise InvalidResponse("The API profile test timed out waiting for text or reasoning.")
            await asyncio.wait((task,), timeout=min(0.1, deadline - now, answer.test_deadline - now))
            if activity and not task.done() and not cancelled.is_set():
                activity.flush()
        if not cancelled.is_set():
            result = task.result()
            if activity:
                activity.flush(final=True)
            return result
    except aiohttp.ConnectionTimeoutError:
        raise InvalidResponse("The connection to the API timed out.") from None
    except aiohttp.SocketTimeoutError:
        seconds = profile["generation"]["timeout_seconds"]
        raise InvalidResponse(f"The API stream timed out after {seconds} s without data.") from None
    except asyncio.TimeoutError:
        if data is not None and profile["generation"]["stream"] and time.monotonic() < deadline:
            raise InvalidResponse("The API request timed out before the stream started.") from None
        raise InvalidResponse("The API request timed out.") from None
    except InvalidResponse:
        raise
    except (OSError, aiohttp.ClientError, UnicodeError, ValueError):
        raise InvalidResponse("Could not reach the configured HTTPS endpoint or read its response.") from None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    # Keep local cancellation outside the handler for transport and decoding errors.
    raise ValueError("Generation cancelled.")
