"""One guard and one bounded, redacted activity stream for Workbench operations."""

from __future__ import annotations

import json
import re
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple

MAX_LOG_LINE = 1024 * 1024
MAX_OPERATION_LOG = 16 * 1024 * 1024


class AgentBusy(ValueError):
    """An agent operation already owns the service."""


def _activity_entries(text: str, *, large_grok_results: bool = False) -> List[Dict[str, str]]:
    """Decode the runner's activity envelope before accepting its text."""
    record = json.loads(text.removeprefix("ARISU_ACTIVITY "))
    if (
        not isinstance(record, dict)
        or set(record) != {"version", "entries"}
        or type(record["version"]) is not int
        or record["version"] != 1
        or not isinstance(record["entries"], list)
    ):
        raise ValueError("invalid activity envelope")
    for entry in record["entries"]:
        # Only the host creates append records. Provider messages are
        # full snapshots, including those from existing Docker images.
        if (
            not isinstance(entry, dict)
            or set(entry) != {"id", "kind", "text", "details"}
            or not all(isinstance(value, str) for value in entry.values())
            or entry["kind"] not in ("analysis", "agent", "tool", "details", "progress", "error")
        ):
            raise ValueError("invalid activity entry")
    entries = record["entries"]
    if large_grok_results:
        if not entries or any(entry["kind"] != "tool" or entry["text"] != "Tool result" for entry in entries):
            raise ValueError("expected Grok tool results")
        # Only serialized tool text can use the larger frame budget. Count the
        # remaining wire bytes, including IDs, repeated fields and whitespace.
        details_size = sum(len(json.dumps(entry["details"], ensure_ascii=False).encode("utf-8")) - 2 for entry in entries)
        if len(text.encode("utf-8")) - details_size > MAX_LOG_LINE:
            raise ValueError("oversized tool result envelope")
    return entries


class Operations:
    """Own admission, progress and paging for one operation at a time."""

    def __init__(self):
        self.guard = threading.Lock()
        self.discovery = threading.RLock()
        self.stopping = threading.Event()
        self.logs: List[str] = []
        self.log_lock = threading.Lock()
        self.log_bytes = 0
        self.log_items: Dict[Tuple[str, str], Dict[str, str]] = {}
        self.log_session: Dict[str, Any] = {}
        self.operation: Optional[Dict[str, Any]] = None

    def begin_logs(self, agent: str, action: str, job: str = ""):
        """Replace the previous session only after the caller owns the operation guard."""
        with self.log_lock:
            self.operation = {"agent": agent, "action": action, "state": "running"}
            self.logs.clear()
            self.log_bytes = 0
            self.log_items.clear()
            self.log_session = {"session": uuid.uuid4().hex, "agent": agent, "action": action, "job": job, "state": "running"}

    def finish_logs(self, state: str):
        """Retain the current session for its open viewers until the next operation."""
        with self.log_lock:
            self.log_session["state"] = state
            if self.operation:
                self.operation["state"] = state

    def read_logs(self, session: str = "", cursor: int = 0, job: str = "") -> Dict[str, Any]:
        """Page the current session atomically, without replaying old jobs or history."""
        with self.log_lock:
            if job and job != self.log_session.get("job"):
                return {"session": "", "lines": [], "cursor": 0, "more": False}
            start = min(cursor, len(self.logs)) if session == self.log_session.get("session") else 0
            end, size = start, 0
            while end < len(self.logs) and end - start < 128 and size < 256 * 1024:
                size += len(self.logs[end])
                end += 1
            return {**self.log_session, "lines": self.logs[start:end], "cursor": end, "more": end < len(self.logs)}

    def log(self, text: str) -> int:
        """Retain redacted updates; return their byte charge for the operation budget."""

        def redact(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: redact(item) for key, item in value.items()}
            if isinstance(value, list):
                return [redact(item) for item in value]
            if not isinstance(value, str):
                return value
            value = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", value)
            value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
            value = re.sub(r"(?i)(bearer\s+|(?:access_token|refresh_token|api_key)[\"' :=]+)\S+", r"\1[redacted]", value)
            value = re.sub(r"\b(?:sk-|xai-)[A-Za-z0-9_-]{16,}", "[redacted]", value)
            return "".join(c for c in value if c in "\n\t" or ord(c) >= 32)

        raw_size = len(text.encode("utf-8")) + 1
        entries = None
        if text.startswith("ARISU_ACTIVITY "):
            try:
                entries = redact(_activity_entries(text))
            except (ValueError, RecursionError):
                text = "[details] Invalid activity record"
        else:
            text = redact(str(text))
        with self.log_lock:
            updates: Dict[Tuple[str, str], Dict[str, str]] = {}
            if entries is not None:
                compact = []
                for entry in entries:
                    if not entry["id"]:
                        compact.append(entry)
                        continue
                    key = entry["kind"], entry["id"]
                    previous = updates.get(key, self.log_items.get(key))
                    if previous == entry:
                        continue
                    updates[key] = entry
                    if previous and all(entry[field].startswith(previous[field]) for field in ("text", "details")):
                        # Compare complete redacted snapshots, so credentials split
                        # across provider chunks never bypass redaction in a suffix.
                        compact.append(
                            {**entry, **{field: entry[field][len(previous[field]) :] for field in ("text", "details")}, "append": True}
                        )
                    else:
                        compact.append(entry)
                if not compact:
                    return 0
                text = "ARISU_ACTIVITY " + json.dumps({"version": 1, "entries": compact}, ensure_ascii=False)
            size = len(text.encode("utf-8")) + 1
            if self.log_bytes + size > MAX_OPERATION_LOG:
                raise ValueError("operation log exceeds 16 MiB; stopped without truncating output")
            self.logs.append(text)
            self.log_bytes += size
            self.log_items.update(updates)
            # Malformed frames and plain diagnostics cannot evade the transport
            # limit by collapsing to a short redacted message.
            return size if entries is not None else max(size, raw_size)
