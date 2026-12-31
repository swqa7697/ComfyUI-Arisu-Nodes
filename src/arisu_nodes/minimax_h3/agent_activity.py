"""One guard and one bounded, redacted activity stream for Workbench operations."""

from __future__ import annotations

import json
import re
import threading
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

MAX_LOG_LINE = 1024 * 1024
MAX_OPERATION_LOG = 16 * 1024 * 1024
MAX_REASONING_PREVIEW = 2 * 1024 * 1024


def _redact(text: str, secret: str = "", final: bool = True) -> str:
    """Match secrets after stripping terminal escapes and non-printing controls."""
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", text)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\ud800-\udfff]", "", text)
    text = re.sub(r"""(?i)data:image/[^\s"'<>)]*""", "[image omitted]", text)
    if secret:
        text = text.replace(secret, "[redacted]")
        if not final:
            # A later delta could complete a credential. Do not publish its prefix yet.
            start = text.find(secret[0], max(0, len(text) - len(secret) + 1))
            while start >= 0:
                if secret.startswith(text[start:]):
                    text = text[:start]
                    break
                start = text.find(secret[0], start + 1)
    text = re.sub(r"(?i)(bearer\s+|(?:access_token|refresh_token|api_key)[\"' :=]+)\S+", r"\1[redacted]", text)
    return re.sub(r"\b(?:sk-|xai-)[A-Za-z0-9_-]{16,}", "[redacted]", text)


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
        self.preview_full = False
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
            self.preview_full = False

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

    def log(self, text: str, *, namespace: Optional[str] = None) -> int:
        """Retain redacted updates; return their byte charge for the operation budget."""
        raw_size = len(text.encode("utf-8")) + 1
        entries = None
        if text.startswith("ARISU_ACTIVITY "):
            try:
                entries = [{k: _redact(v) for k, v in row.items()} for row in _activity_entries(text)]
                # CLI sessions can reuse event IDs for each independent writer.
                if namespace:
                    for row in entries:
                        if row["id"]:
                            row["id"] = namespace + ":" + row["id"]
            except (ValueError, RecursionError):
                text = "[details] Invalid activity record"
        else:
            text = _redact(text)
        return self._store(entries, text=text, raw_size=raw_size, preview=namespace is not None)

    def _store(self, entries: Optional[List[Dict[str, str]]], *, text: str = "", raw_size: int = 0, preview: bool = False) -> int:
        """Compact redacted snapshots and account for the stored wire size."""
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
            # Malformed frames and plain diagnostics retain their full transport charge.
            # A Docker task still has its own hard limit even when previous writers
            # exhausted the shared preview space.
            charge = size if entries is not None else max(size, raw_size)
            if preview and (self.preview_full or self.log_bytes + size > MAX_OPERATION_LOG - 64 * 1024):
                if self.preview_full:
                    self.log_items.update(updates)
                    return charge
                self.preview_full = True
                text = "[progress] Activity limit reached. Generation continues without further response previews."
                size = len(text.encode("utf-8")) + 1
            if self.log_bytes + size > MAX_OPERATION_LOG:
                raise ValueError("operation log exceeds 16 MiB; stopped without truncating output")
            self.logs.append(text)
            self.log_bytes += size
            self.log_items.update(updates)
            return charge


class ApiActivity:
    """Batch one call's display-only text into the same snapshots as the CLI agents."""

    def __init__(self, operations: Operations, secret: str, call: int, *, reasoning_only: bool = False):
        self.operations = operations
        self.secret = secret
        self.call = call
        self.reasoning_only = reasoning_only
        self.parts = {"analysis": bytearray()}
        if not reasoning_only:
            self.parts["agent"] = bytearray()
        self.pending: Set[str] = set()

    def add(self, kind: str, text: Any):
        if not isinstance(text, str) or not text or self.operations.preview_full or kind not in self.parts:
            return
        # Bound stored reasoning even when many events arrive between flushes.
        # Never finalize a partial snapshot that could end mid-credential.
        part = self.parts[kind]
        encoded = text.encode("utf-8", errors="ignore")
        if kind == "analysis" and len(part) + len(encoded) > MAX_REASONING_PREVIEW:
            del self.parts[kind]
            self.pending.discard(kind)
            self.operations.log(f"[progress] Reasoning preview reached {MAX_REASONING_PREVIEW // (1024 * 1024)} MiB. Generation continues.")
            return
        part.extend(encoded)
        self.pending.add(kind)

    def flush(self, *, final: bool = False):
        """Publish redacted snapshots at the cancellation poll rate, not per token."""
        if self.operations.preview_full or not (self.pending or final):
            return
        entries = []
        for kind, parts in self.parts.items():
            if parts and (kind in self.pending or final):
                text = _redact(parts.decode("utf-8"), self.secret, final)
                if self.reasoning_only:
                    # Omit inline recordings and raw base64 WAV echoes, including across stream deltas.
                    text = re.sub(r"""(?i:data:audio/[^\s"'<>)]*)|UklGR[A-Za-z0-9+/=]*""", "[audio omitted]", text)
                if text:
                    entries.append({"kind": kind, "id": f"api:{self.call}:{kind}", "text": text, "details": ""})
        self.pending.clear()
        if entries:
            self.operations._store(entries, preview=True)
        elif final and self.reasoning_only and "analysis" in self.parts:
            self.operations.log("[progress] The audio service shared no reasoning for this call.")
