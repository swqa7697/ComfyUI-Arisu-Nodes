"""Managed pre-tool gate shared by provider-specific hook adapters."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

from contract import INPUTS, MAX_TEXT, SKILL
from mcp_server import MISSING_DOCUMENT, InvalidArguments, call

AUDIT = Path("/home/agent/tool-audit.jsonl")


class ToolDenied(ValueError):
    """An authorization failure with a payload-free reason for the activity log."""


def check_call(name: str, arguments: Dict[str, Any], root: Path = INPUTS, skill: Path = SKILL) -> bool:
    """Raise on denial. Return False only for a permitted lookup that found no document."""
    if name == "discover":
        if (
            isinstance(arguments, dict)
            and set(arguments) <= {"query", "limit"}
            and isinstance(arguments.get("query"), str)
            and len(arguments["query"]) <= 1024
            and type(arguments.get("limit", 5)) is int
            and 1 <= arguments.get("limit", 5) <= 1000
        ):
            return True
        raise ToolDenied("Invalid search_tool arguments")
    if name == "invalid_wrapper":
        raise ToolDenied("Invalid Grok tool wrapper")
    if name not in ("get_context", "read_skill"):
        raise ToolDenied("Prohibited Workbench tool")
    try:
        result = call(name, arguments, root, skill)
    except InvalidArguments:
        raise ToolDenied(f"Invalid {name} arguments") from None
    except (ValueError, TypeError, KeyError, OSError):
        reason = (
            "read_skill rejected the document path or contents" if name == "read_skill" else "get_context could not read the task context"
        )
        raise ToolDenied(reason) from None
    return not result.get("_meta", {}).get(MISSING_DOCUMENT)


def authorize(name: str, arguments: Dict[str, Any], root: Path = INPUTS, skill: Path = SKILL) -> bool:
    """Check permission for provider events that need only the allow/deny decision."""
    try:
        check_call(name, arguments, root, skill)
        return True
    except ToolDenied:
        return False


def main(normalize: Callable[[Dict[str, Any]], Tuple[str, Dict[str, Any]]], provider: str):
    """Always emit a denial on malformed input; persist decisions for the runner."""
    allowed, name, arguments = False, "invalid", {}
    missing_document = False
    reason = "Workbench permits only context and selected skill text."
    message = {}
    try:
        raw = sys.stdin.buffer.read(MAX_TEXT + 1)
        if len(raw) <= MAX_TEXT:
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise TypeError("invalid hook message")
            if isinstance(message, dict) and message.get("hook_event_name") == "PreToolUse":
                name, arguments = normalize(message)
                try:
                    missing_document = not check_call(name, arguments)
                    allowed = True
                except ToolDenied as error:
                    reason = str(error)
        record = {
            "tool": name,
            "arguments": arguments,
            "allowed": allowed,
            "source_tool": str(message.get("toolName", message.get("tool_name", "")))[:128],
        }
        if missing_document:
            record["missing_document"] = True
        if not allowed:
            record = {"tool": name, "allowed": False, "reason": reason}
        descriptor = os.open(AUDIT, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w") as output:
            output.write(json.dumps(record) + "\n")
    except (ValueError, TypeError, KeyError, OSError):
        allowed = False
    if provider == "codex":
        result = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow" if allowed else "deny",
                "permissionDecisionReason": reason,
            }
        }
    else:
        result = {"decision": "allow" if allowed else "deny", "reason": reason}
    print(json.dumps(result), flush=True)
