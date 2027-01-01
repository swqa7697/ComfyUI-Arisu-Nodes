"""Grok discovery, fixed invocation and event validation."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from contract import INPUTS, POLICY_REVISION, contained_file, read_text
from events import EventValidationError, ProviderResultError, failure_reason
from gate import ToolDenied, check_call
from process import rpc, run
from prompts import INSTRUCTION_LIMIT

from agents.grok.hook import normalize

BASIC = ("low", "medium", "high")
PROMPT_LIMIT = 384 * 1024 * 1024

# Error strings can quote private inputs. Only these fixed codes and HTTP
# status numbers may cross the container boundary with the failure reason.
ERROR_CODES = {
    "invalid_api_key": "auth",
    "permission_denied": "permission",
    "permission-denied": "permission",
    "content_policy_violation": "content_policy",
    "insufficient_quota": "usage_limit",
    "rate_limit_exceeded": "rate_limit",
    "context_length_exceeded": "token_limit",
    "invalid_request_error": "bad_request",
    "model_not_found": "model_not_found",
    "request_too_large": "request_size",
    "server_error": "unavailable",
    "overloaded_error": "unavailable",
    "econnreset": "connection",
    "econnrefused": "connection",
    "enotfound": "connection",
    "etimedout": "timeout",
}
HTTP_FAILURES = {
    400: "bad_request",
    401: "auth",
    403: "permission",
    408: "timeout",
    413: "request_size",
    422: "bad_request",
    429: "rate_limit",
    504: "timeout",
}
# Grok wraps several different refusals in the same 403 permission-denied
# envelope. Only the reported detail can distinguish them, even after tool use.
DENIAL_PHRASES = {
    "content_policy": ("content violates usage guidelines", "failed check: safety_check_type_"),
    "refusal": ("i can't help with that request", "the model refused to continue"),
    "subscription": ("requires a grok subscription",),
    "model_access": (
        "does not have access to model",
        "does not have access to the model",
        "doesn't have access to model",
        "doesn't have access to the model",
    ),
    "auth": ("unauthenticated:bad-credentials", "oauth2 access token could not be validated"),
    "usage_limit": ("used all available credits", "reached its monthly spending limit"),
}
ERROR_PHRASES = {
    **DENIAL_PHRASES,
    "permission": ("permission denied", "access denied", "forbidden"),
    "model_not_found": ("model not found", "model does not exist"),
    "request_size": ("payload too large", "request too large", "request entity too large"),
    "bad_request": ("bad request", "invalid request"),
    "connection": ("broken pipe", "unexpected eof", "stream ended unexpectedly", "dns error"),
    "invalid_response": ("invalid json response", "failed to decode response", "error decoding response body"),
}


def _valid_window(value: Any) -> bool:
    # Token counts must survive JSON round trips through the browser exactly.
    return type(value) is int and 0 < value <= 2**53 - 1


def inspect() -> Dict[str, Any]:
    version = run(["grok", "--version"])
    help_text = run(["grok", "--help"])
    if version.returncode or not all(
        flag in help_text.stdout
        for flag in ("--tools", "--disable-web-search", "--system-prompt-override", "--prompt-file", "--include-partial-messages")
    ):
        raise ValueError("Grok policy controls are unavailable")
    result = run(["grok", "--no-auto-update", "inspect", "--json"])
    if result.returncode:
        raise ValueError("Grok policy discovery failed")
    configured = json.loads(result.stdout)
    # Inspect is also checked in the actual generation init event, after CLI flags.
    if not isinstance(configured, dict):
        raise TypeError("invalid Grok policy discovery")
    for key in ("skills", "plugins", "marketplaces", "lspServers", "projectInstructions"):
        if configured.get(key):
            raise ValueError("Grok discovered unauthorized " + key)
    servers = configured.get("mcpServers", [])
    if len(servers) != 1 or servers[0].get("name") != "workbench" or servers[0].get("target") != "/usr/local/bin/python":
        raise ValueError("Grok MCP configuration mismatch")
    hooks = configured.get("hooks", [])
    # Requirements and the fresh user config can each report the same hook.
    # Every discovered entry must still be the immutable Workbench command.
    if (
        not isinstance(hooks, list)
        or not hooks
        or any(
            not isinstance(hook, dict)
            or hook.get("hookType") != "command"
            or hook.get("target") != "/usr/local/bin/python /opt/workbench/agents/grok/hook.py"
            for hook in hooks
        )
    ):
        raise ValueError("Grok managed hook mismatch")
    if any(hook.get("event") != "pre_tool_use" or hook.get("matcher") != ".*" for hook in hooks):
        raise ValueError("Grok managed hook coverage mismatch")
    listed = run(["grok", "--no-auto-update", "models"])
    authenticated = listed.returncode == 0 and ("You are logged in with " in listed.stdout or "You are using XAI_API_KEY." in listed.stdout)
    models = []
    if authenticated:
        data = rpc(
            ["grok", "--no-auto-update", "agent", "stdio"],
            "_x.ai/models/list",
            {"clientInfo": {"name": "arisu", "version": "1.0"}, "protocolVersion": 1, "clientCapabilities": {}},
            {},
        )
        data = data.get("result", data)
        for item in data.get("availableModels", []):
            meta = item.get("_meta", {})
            efforts = meta.get("supportedReasoningEfforts", meta.get("reasoningEfforts", []))
            efforts = [e.get("value", e.get("id")) if isinstance(e, dict) else e for e in efforts]
            default_window = meta.get("totalContextTokens")
            choices = meta.get("contextWindows")
            windows = list(dict.fromkeys(w for w in choices if _valid_window(w))) if isinstance(choices, list) else []
            models.append(
                {
                    "id": item["modelId"],
                    "name": item.get("name", item["modelId"]),
                    "efforts": [e for e in BASIC if e in efforts],
                    "default_context_window": default_window if _valid_window(default_window) else None,
                    "context_windows": windows,
                    "default": item["modelId"] == data.get("currentModelId"),
                }
            )
    return {
        "version": version.stdout.strip(),
        "authenticated": authenticated,
        "policy_ready": True,
        "policy_revision": POLICY_REVISION,
        "models": models,
    }


def write_prompt(path: Path, prompt: str, assets: List[Dict[str, Any]]):
    """Stream the complete UTF-8 JSON payload within the temporary-file budget."""
    output = path.open("xb")
    try:
        with output:

            def write(text: str):
                data = text.encode("utf-8")
                if output.tell() + len(data) > PROMPT_LIMIT:
                    raise ValueError("Grok attachments exceed the bounded prompt budget")
                output.write(data)

            write("[" + json.dumps({"type": "text", "text": prompt}, ensure_ascii=False))
            for asset in assets:
                identity = {key: value for key, value in asset.items() if key != "file"}
                write("," + json.dumps({"type": "text", "text": json.dumps(identity, ensure_ascii=False)}, ensure_ascii=False))
                write(',{"type": "image", "mimeType": "image/webp", "data": "')
                with contained_file(INPUTS, asset["file"]).open("rb") as source:
                    # Multiples of three keep padding confined to the final Base64 chunk.
                    while chunk := source.read(3 * 65536):
                        write(base64.b64encode(chunk).decode("ascii"))
                write('"}')
            write("]")
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def command(
    model: str, effort: str, prompt: str, assets: List[Dict[str, Any]], instructions: Path, context_window: Optional[int] = None
) -> List[str]:
    if context_window is not None:
        if not _valid_window(context_window):
            raise ValueError("invalid Grok context window")
        # Headless Grok reads this defaults layer from its disposable home; remote
        # sync stays disabled and the image-owned user and system policies take precedence.
        key = json.dumps(model, ensure_ascii=False).replace("\x7f", "\\u007f")
        with Path("/home/agent/.grok/managed_config.toml").open("x", encoding="utf-8") as config:
            config.write(f"[model.{key}]\ncontext_window = {context_window}\n")
    prompt_file = Path("/tmp/workbench-prompt.json")
    # File input avoids ARG_MAX; reserve 128 MiB of /tmp for other CLI files.
    write_prompt(prompt_file, prompt, assets)
    arguments = [
        "grok",
        "--no-auto-update",
        "--prompt-file",
        str(prompt_file),
        "--model",
        model,
        "--output-format",
        "streaming-messages-json",
        "--include-partial-messages",
        "--permission-mode",
        "dontAsk",
        "--no-subagents",
        "--no-plan",
        "--disable-web-search",
        "--tools",
        "search_tool,use_tool",
        "--system-prompt-override",
        read_text(instructions, INSTRUCTION_LIMIT),
    ]
    if effort:
        arguments += ["--effort", effort]
    return arguments


def _startup(value: Dict[str, Any]):
    """Validate authorization separately from the MCP startup snapshot."""
    tools = value.get("tools")
    if not isinstance(tools, list) or any(not isinstance(tool, str) for tool in tools):
        raise EventValidationError("Grok malformed tool list")
    permitted = {"search_tool", "use_tool", "workbench__get_context", "workbench__read_skill"}
    if set(tools) - permitted:
        raise EventValidationError("Grok advertised prohibited tools")
    if value.get("permissionMode") != "dontAsk":
        raise EventValidationError("Grok permission mode mismatch")
    servers = value.get("mcp_servers")
    if not isinstance(servers, list):
        raise EventValidationError("Grok malformed MCP server list")
    if len(servers) != 1:
        raise EventValidationError("Grok expected exactly one MCP server")
    server = servers[0]
    if not isinstance(server, dict) or any(not isinstance(server.get(key), str) for key in ("name", "status")):
        raise EventValidationError("Grok malformed MCP server entry")
    if server["name"] != "workbench":
        raise EventValidationError("Grok unauthorized MCP server")
    status = server["status"]
    # Grok snapshots MCP before its prompt-time startup wait. Pending is valid;
    # the runner still requires both managed MCP reads before accepting output.
    if status in ("pending", "connected"):
        return
    failures = {
        "failed": "Grok MCP connection failed",
        "disabled": "Grok MCP server disabled",
        "needs-auth": "Grok MCP authentication required",
    }
    raise EventValidationError(failures.get(status, "Grok unsupported MCP status"))


def _content(value: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Check the message envelope before interpreting individual blocks."""
    message = value.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), list):
        raise EventValidationError("Grok malformed message content")
    content = message["content"]
    if any(not isinstance(block, dict) or not isinstance(block.get("type"), str) for block in content):
        raise EventValidationError("Grok malformed content block")
    return content


def _assistant(content: List[Dict[str, Any]]):
    for block in content:
        kind = block["type"]
        if kind == "tool_use":
            if not isinstance(block.get("name"), str) or not isinstance(block.get("input"), dict):
                raise EventValidationError("Grok malformed tool call")
            name, arguments = normalize({"toolName": block["name"], "toolInput": block["input"]})
            try:
                check_call(name, arguments)
            except ToolDenied as error:
                raise EventValidationError(str(error)) from None
        elif kind in ("text", "thinking"):
            field = "text" if kind == "text" else "thinking"
            if not isinstance(block.get(field), str):
                raise EventValidationError("Grok malformed assistant text")
        else:
            raise EventValidationError("Grok unsupported assistant content")


def _tool_results(content: List[Dict[str, Any]]):
    for block in content:
        if block["type"] != "tool_result":
            raise EventValidationError("Grok unsupported user content")
        if not isinstance(block.get("is_error", False), bool):
            raise EventValidationError("Grok malformed tool result")
        if block.get("is_error"):
            raise EventValidationError("Grok reader failed")
        result = block.get("content", [])
        if isinstance(result, str):
            continue
        if not isinstance(result, list) or any(
            not isinstance(item, dict)
            or not isinstance(item.get("type"), str)
            or (item["type"] == "text" and not isinstance(item.get("text"), str))
            for item in result
        ):
            raise EventValidationError("Grok malformed tool result content")


def check_large_tool_result(event: Dict[str, Any], wire_bytes: int, envelope_limit: int):
    """Allow extra wire bytes only for the text of a successful tool result."""
    if event.get("type") != "user":
        raise EventValidationError("agent event exceeds limit")
    content = _content(event)
    _tool_results(content)
    for block in content:
        result = block.get("content")
        if isinstance(result, str):
            texts = [result]
        elif isinstance(result, list) and all(item["type"] == "text" for item in result):
            texts = [item["text"] for item in result]
        else:
            raise EventValidationError("agent event exceeds limit")
        # Grok emits UTF-8 JSON. Exclude just the escaped string contents,
        # leaving the quotes, metadata and whitespace under the ordinary limit.
        wire_bytes -= sum(len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2 for text in texts)
    if wire_bytes > envelope_limit:
        raise EventValidationError("agent event exceeds limit")


def _partial(value: Dict[str, Any]):
    """Validate display deltas; completed messages still authorize every tool call."""
    partial = value.get("event")
    if not isinstance(partial, dict):
        raise EventValidationError("Grok malformed partial event")
    kind = partial.get("type")
    if kind == "message_start":
        message = partial.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("id"), str) or not message["id"] or message.get("content") != []:
            raise EventValidationError("Grok malformed partial message")
    elif kind in ("content_block_start", "content_block_delta", "content_block_stop"):
        if type(partial.get("index")) is not int or partial["index"] < 0:
            raise EventValidationError("Grok malformed partial index")
        if kind == "content_block_start":
            block = partial.get("content_block")
            if not isinstance(block, dict):
                raise EventValidationError("Grok malformed partial block")
            if block.get("type") == "tool_use":
                if block.get("name") not in ("search_tool", "use_tool", "workbench__get_context", "workbench__read_skill"):
                    raise EventValidationError("Grok attempted a prohibited tool")
                if not isinstance(block.get("id"), str) or block.get("input") != {}:
                    raise EventValidationError("Grok malformed partial tool")
            else:
                _assistant([block])
        elif kind == "content_block_delta":
            delta = partial.get("delta")
            if not isinstance(delta, dict):
                raise EventValidationError("Grok malformed partial delta")
            field = {
                "text_delta": "text",
                "thinking_delta": "thinking",
                "signature_delta": "signature",
                "input_json_delta": "partial_json",
            }.get(delta.get("type"))
            if field is None or not isinstance(delta.get(field), str):
                raise EventValidationError("Grok unsupported partial delta")
    elif kind == "message_delta":
        if not isinstance(partial.get("delta"), dict):
            raise EventValidationError("Grok malformed partial message delta")
    elif kind != "message_stop":
        raise EventValidationError("Grok unsupported partial event")


def _http_status(item: Dict[str, Any]) -> Optional[int]:
    """Read a client or server error status from structured error fields."""
    for key in ("http_status", "status_code", "status", "code"):
        number = item.get(key)
        if isinstance(number, str) and re.fullmatch(r"[45][0-9]{2}", number):
            number = int(number)
        if type(number) is int and 400 <= number < 600:
            return number
    return None


def _execution_error(value: Dict[str, Any]) -> ProviderResultError:
    """Classify terminal errors without exporting provider text or arbitrary identifiers."""
    errors = value.get("errors")
    items = errors[:8] if isinstance(errors, list) else [errors]
    messages: List[str] = []
    status: Optional[int] = None
    for item in [value, value.get("error"), *items]:
        if isinstance(item, str):
            messages.append(item[:2048])
        elif isinstance(item, dict):
            status = status or _http_status(item)
            keys = ("code", "error_code", "message", "detail")
            for key in keys if item is value else (*keys, "type", "error"):
                field = item.get(key)
                if isinstance(field, str):
                    messages.append(field[:2048])
    detail = "\n".join(messages).strip().lower().replace("’", "'")
    if status is None:
        match = re.search(r"\b(?:http(?:/[0-9.]+)?(?: error)?|status(?: code)?|api error|error code)[:= \t]+([45][0-9]{2})\b", detail)
        if match:
            status = int(match[1])
    # A permission-denied wrapper can precede a more specific provider code.
    code = ""
    for word in re.findall(r"[\w-]+", detail):
        if word in ERROR_CODES:
            code = word
            if ERROR_CODES[word] != "permission":
                break
    reason = failure_reason(value, detail)
    # A per-minute token limit is a rate limit, not a context window limit.
    if (status == 429 or code == "rate_limit_exceeded") and reason == "token_limit":
        reason = "rate_limit"
    elif reason == "execution":
        if code:
            reason = ERROR_CODES[code]
        elif status is not None:
            reason = HTTP_FAILURES.get(status, "unavailable" if status >= 500 else "http_error")
        elif not detail:
            reason = "no_details"
    if reason in ("permission", "execution"):
        phrases = DENIAL_PHRASES if reason == "permission" else ERROR_PHRASES
        for category, markers in phrases.items():
            if any(marker in detail for marker in markers):
                reason = category
                break
    return ProviderResultError(reason, http_status=status, error_code=code)


def _result(value: Dict[str, Any]) -> str:
    """Read the terminal status without treating a partial answer as a successful result."""
    subtype = value.get("subtype")
    stop = value.get("stop_reason")
    failed = value.get("is_error", False)
    result = value.get("result", "")
    if not isinstance(failed, bool) or (result is not None and not isinstance(result, str)):
        raise EventValidationError("Grok malformed generation result")
    # A turn limit can carry the same stop reason as a cancellation.
    if subtype == "error_max_turns":
        raise ProviderResultError("turn_limit")
    if subtype == "error_max_structured_output_retries":
        raise ProviderResultError("structured_output")
    if stop in ("max_tokens", "max_output_tokens"):
        raise ProviderResultError("token_limit")
    if stop in ("refusal", "cancelled"):
        raise ProviderResultError(stop)
    if not failed and subtype in (None, "success"):
        # Older success frames carried the final answer in text. An explicit
        # result, including an empty string, takes precedence.
        result = value.get("result", value.get("text", ""))
        if not isinstance(result, str):
            raise EventValidationError("Grok malformed generation result")
        return result
    raise _execution_error(value)


def event(value: Dict[str, Any]) -> Optional[str]:
    """Validate streamed activity and take the answer from the terminal result."""
    kind = value.get("type")
    if not isinstance(kind, str):
        raise EventValidationError("Grok malformed event type")
    if kind == "system" and value.get("subtype") == "init":
        _startup(value)
        return None
    if kind == "stream_event":
        _partial(value)
        return None
    if kind == "assistant":
        _assistant(_content(value))
        return None
    if kind == "user":
        _tool_results(_content(value))
        return None
    if kind == "result":
        return _result(value)
    raise EventValidationError("Grok unsupported event")


def is_complete(value: Dict[str, Any]) -> bool:
    """Identify the terminal event after event validation succeeds."""
    return value.get("type") == "result"


def management(action: str) -> List[str]:
    return ["grok", "--no-auto-update", action, *(["--device-auth"] if action == "login" else [])]


def check_stderr(line: str):
    """Tool errors are reported in the validated JSON stream."""
