"""Server-owned Workbench profiles and immutable direct-generation contracts."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import stat
import threading
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from ..common.paths import read_configuration, save_workbench_preferences
from .agent_activity import AgentBusy

MAX_REQUEST = 64 * 1024 * 1024
MAX_IMAGES = 2048
REMOTE_FIELDS = {"label", "model", "base_url", "chat_path", "auth", "generation", "capabilities", "pricing"}
API_FIELDS = REMOTE_FIELDS | {"models_path"}
AUDIO_FIELDS = REMOTE_FIELDS | {"protocol", "language"}
API_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class GenerationRequest:
    """One approved call, with images in final attachment order."""

    stage: str
    system: str
    text: str
    images: Tuple[Path, ...]
    schema: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class GenerationResult:
    """Only a confirmed assistant answer can cross this boundary."""

    text: str
    usage: Optional[Dict[str, int]] = None


def _fields(value: Any, allowed: Set[str]) -> Dict[str, Any]:
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError("Invalid or unsupported Workbench fields.")
    return value


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= limit or value.strip() != value or not value.isprintable():
        raise ValueError("Enter a valid profile name and model ID.")
    return value


def _integer(data: Dict[str, Any], key: str, low: int, high: int) -> int:
    value = data.get(key)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Set {key} between {low} and {high}.")
    return value


def _path(value: Any) -> str:
    if (
        not isinstance(value, str)
        or len(value) > 1024
        or not all(re.fullmatch(r"[a-zA-Z0-9._~-]+", part) and part not in (".", "..") for part in value.split("/"))
    ):
        raise ValueError("Enter an unambiguous relative API path without a query or fragment.")
    return value


def _base_url(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"https://(?:[A-Za-z0-9.\-]+|\[[0-9a-fA-F:]+\])(?::\d{1,5})?(?:/[A-Za-z0-9._~/\-]*)?", value
    ):
        raise ValueError("Use an HTTPS base URL without credentials, query or fragment.")
    parts = urlsplit(value)
    host = parts.hostname or ""
    if parts.port == 0 or not host or len(host) > 253 or parts.netloc.endswith(":"):
        raise ValueError("Invalid API host or port.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if (
            "." not in host
            or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*", host)
            or host.endswith((".localhost", ".local"))
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split("."))
        ):
            raise ValueError("Enter a valid remote host.")
    else:
        if not address.is_global or address.is_multicast or address.is_reserved or getattr(address, "ipv4_mapped", None):
            raise ValueError("Enter a public HTTPS destination.")
    if parts.path not in ("", "/"):
        _path(parts.path[1:].removesuffix("/"))
    return value.removesuffix("/")


def _remote_profile(value: Any, fields: Set[str]) -> Dict[str, Any]:
    """Apply the same transport and authentication policy to both remote purposes."""
    data = dict(_fields(value, fields))
    _text(data.get("label"), 128)
    _text(data.get("model"), 256)
    data["base_url"] = _base_url(data.get("base_url"))
    _path(data.get("chat_path"))
    auth = _fields(data.get("auth"), {"mode", "header"})
    if auth.get("mode") not in ("none", "bearer", "header"):
        raise ValueError("Choose a supported authentication mode.")
    if auth["mode"] == "header":
        name = auth.get("header")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}", name)
            or name.lower().startswith(("proxy-", "sec-", "content-", "x-forwarded-", "x-http-", "x-original-", "x-rewrite-"))
            or name.lower()
            in {
                "host",
                "connection",
                "cookie",
                "authorization",
                "accept",
                "accept-encoding",
                "transfer-encoding",
                "upgrade",
                "trailer",
                "te",
                "expect",
                "forwarded",
                "origin",
                "referer",
                "user-agent",
                "via",
                "keep-alive",
            }
        ):
            raise ValueError("Use a dedicated API key header.")
    else:
        data["auth"] = {"mode": auth["mode"]}
    return data


def audio_profile(value: Any) -> Dict[str, Any]:
    """Accept only the single-clip, structured Chat Completions protocol."""
    data = _remote_profile(value, AUDIO_FIELDS)
    if data.get("protocol") != "audio_chat":
        raise ValueError("Select the audio_chat protocol.")
    language = data.setdefault("language", "auto")
    if language != "auto" and (not isinstance(language, str) or not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}", language)):
        raise ValueError("Choose auto or a language code such as zh-CN.")
    limits = _fields(data.get("capabilities"), {"max_request_bytes"})
    _integer(limits, "max_request_bytes", 1, MAX_REQUEST)
    generation = _fields(data.get("generation"), {"max_tokens_field", "output_tokens", "structured_output", "timeout_seconds", "stream"})
    _integer(generation, "output_tokens", 1, 8192)
    _integer(generation, "timeout_seconds", 1, 3600)
    if (
        generation.get("max_tokens_field") not in ("max_tokens", "max_completion_tokens")
        or generation.get("structured_output") not in ("json_object", "json_schema")
        or type(generation.get("stream", False)) is not bool
    ):
        raise ValueError("Select a supported token field, JSON response format and streaming option.")
    data["generation"] = {"stream": False, **generation}
    if data.get("pricing") is not None:
        prices = _fields(data["pricing"], {"currency", "per_minute"})
        if not re.fullmatch("[A-Z]{3}", prices.get("currency", "")) or not re.fullmatch(
            r"[0-9]{1,10}(?:\.[0-9]{1,10})?", prices.get("per_minute", "")
        ):
            raise ValueError("Enter a three-letter currency code and a price per minute, or omit pricing.")
    return data


def api_profile(value: Any) -> Dict[str, Any]:
    """Validate every transport field, including configuration read back from disk."""
    data = _remote_profile(value, API_FIELDS)
    if data.get("models_path") not in (None, ""):
        _path(data["models_path"])
    else:
        data["models_path"] = None
    limits = _fields(
        data.get("capabilities"), {"vision", "max_images", "image_types", "context_tokens", "max_output_tokens", "max_request_bytes"}
    )
    window = _integer(limits, "context_tokens", 1, 4_000_000)
    output = _integer(limits, "max_output_tokens", 1, 262144)
    _integer(limits, "max_request_bytes", 1, MAX_REQUEST)
    if type(limits.get("vision")) is not bool:
        raise ValueError("Specify whether this model accepts images.")
    if limits["vision"]:
        _integer(limits, "max_images", 1, MAX_IMAGES)
        types = limits.get("image_types")
        if not isinstance(types, list) or not 1 <= len(types) <= 2 or any(t not in ("image/webp", "image/png") for t in types):
            raise ValueError("Choose WebP or PNG for visual requests.")
    else:
        data["capabilities"] = {**limits, "max_images": 0, "image_types": []}
    generation = _fields(
        data.get("generation"),
        {
            "max_tokens_field",
            "output_tokens",
            "reasoning_effort",
            "stream",
            "structured_output",
            "timeout_seconds",
            "temperature",
            "top_p",
            "seed",
        },
    )
    _integer(generation, "output_tokens", 1, min(window - 1, output))
    _integer(generation, "timeout_seconds", 1, 3600)
    if (
        generation.get("max_tokens_field") not in ("max_tokens", "max_completion_tokens")
        or generation.get("structured_output") not in ("json_object", "json_schema", "fenced_json")
        or type(generation.get("stream")) is not bool
    ):
        raise ValueError("Check the token field, streaming and structured output mode.")
    if "reasoning_effort" in generation and generation["reasoning_effort"] not in API_EFFORTS:
        raise ValueError("Choose a supported reasoning effort or use the model default.")
    for key, high in (("temperature", 2), ("top_p", 1)):
        if key in generation and (type(generation[key]) not in (float, int) or not 0 <= generation[key] <= high):
            raise ValueError("Invalid " + key)
    if "seed" in generation:
        _integer(generation, "seed", 0, 2**63 - 1)
    if data.get("pricing") is not None:
        prices = _fields(data["pricing"], {"currency", "input_per_million", "output_per_million", "effective_date"})
        if not re.fullmatch("[A-Z]{3}", prices.get("currency", "")):
            raise ValueError("Use a three-letter currency code.")
        for key in ("input_per_million", "output_per_million"):
            if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10})?", prices.get(key, "")):
                raise ValueError("Enter both prices per million tokens or omit pricing.")
        if "effective_date" in prices:
            try:
                date.fromisoformat(prices["effective_date"])
            except (TypeError, ValueError):
                raise ValueError("Choose a valid price date.") from None
    return data


def _saved_remote(kind: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """Revalidate saved fields before use, keeping credentials out of public views."""
    if kind == "audio":
        return audio_profile({k: v for k, v in row.items() if k not in ("credential_ref", "revision")})
    return api_profile({k: v for k, v in row.items() if k in API_FIELDS})


def _binding(identifier: str, profile: Dict[str, Any]) -> str:
    # Preserve the existing writing-key binding. Audio uses a separate domain.
    if profile.get("protocol") == "audio_chat":
        target = ["audio", identifier, profile["protocol"], profile["base_url"], profile["chat_path"], profile["auth"]]
    else:
        target = [identifier, *(profile[key] for key in ("base_url", "chat_path", "models_path", "auth"))]
    return hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()


class Profiles:
    """Resolve current server settings and bind private credentials to one destination."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.lock = threading.RLock()
        self.native: Any = None

    def _rows(self, kind: str) -> Dict[str, Any]:
        workbench = read_configuration(self.directory).get("workbench", {})
        if not isinstance(workbench, dict) or not isinstance(workbench.get(kind, {}), dict):
            raise TypeError("Invalid Workbench configuration.")
        rows = workbench.get(kind, {}).get("profiles", {})
        if not isinstance(rows, dict) or len(rows) > 128:
            raise ValueError("Invalid Workbench profiles.")
        return rows

    def _key(self, ref: str) -> Path:
        if not re.fullmatch("[0-9a-f]{32}", ref) or self.directory.is_symlink():
            raise ValueError("Invalid credential location.")
        return self.directory / (".workbench-key-" + ref)

    def credential(self, profile: Dict[str, Any]) -> str:
        """Read a private, destination-bound key only for an explicit network action."""
        if profile["auth"]["mode"] == "none":
            return ""
        try:
            path = self._key(profile.get("credential_ref", ""))
            if path.is_symlink():
                raise ValueError
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8257:
                    raise ValueError
                binding, secret = stream.read(8258).decode("ascii").split("\n", 1)
                if binding == _binding(profile["id"], profile) and re.fullmatch(r"[!-~]{1,8192}", secret):
                    return secret
        except (OSError, ValueError, TypeError):
            pass
        raise ValueError("Set the API key for this destination in Settings.")

    def _public(self, kind: str, identifier: str, row: Dict[str, Any], models: Dict[str, str]) -> Dict[str, Any]:
        item = {"id": identifier, "kind": kind, "revision": row["revision"], "ready": True, "error": ""}
        if kind in ("api", "audio"):
            item.update(_saved_remote(kind, row))
            item["destination"] = item["base_url"] + "/" + item["chat_path"]
            configured = False
            if item["auth"]["mode"] != "none":
                ref = row.get("credential_ref")
                configured = bool(ref and self._key(ref).is_file() and not self._key(ref).is_symlink())
                if not configured:
                    item.update(ready=False, error="Enter a key for this destination.")
            item["auth"] = {**item["auth"], "configured": configured}
        else:
            item.update({k: row[k] for k in ("label", "model", "model_id", "model_revision", "options")})
            if models.get(item["model_id"]) != item["model_revision"]:
                item.update(ready=False, error="This installed model changed or is unavailable. Select it again.")
        return item

    def public(self, native: Dict[str, Any]) -> List[Dict[str, Any]]:
        """List settings without reading credentials or contacting external services."""
        models = {m["id"]: m["revision"] for m in native["models"]}
        result = []
        with self.lock:
            for kind in ("api", "native", "audio"):
                try:
                    rows = self._rows(kind)
                except (ValueError, TypeError, OSError):
                    continue
                for identifier, row in rows.items():
                    try:
                        result.append(self._public(kind, identifier, row, models))
                    except (KeyError, ValueError, TypeError, OSError):
                        result.append({"kind": kind, "id": identifier, "ready": False, "error": "Invalid profile. Check Settings."})
        return result

    def change(self, value: Dict[str, Any]) -> Dict[str, Any]:
        """Apply an explicit revision-checked profile action with no network access."""
        action, kind = value.get("action"), value.get("kind")
        if kind not in ("api", "native", "audio") or action not in ("create", "edit", "duplicate", "delete"):
            raise ValueError("Invalid profile action.")
        allowed = {"action", "kind"}
        if action != "create":
            allowed.update(("id", "revision"))
        if action in ("create", "edit"):
            allowed.add("profile")
            if kind in ("api", "audio"):
                allowed.add("secret")
        if action == "delete":
            allowed.add("confirm")
            if value.get("confirm") is not True:
                raise ValueError("Confirm profile removal.")
        _fields(value, allowed)
        with self.lock:
            rows = self._rows(kind)
            previous = {}
            identifier = value.get("id")
            if action != "create":
                previous = rows.get(identifier)
                if not previous or previous["revision"] != value.get("revision"):
                    raise AgentBusy("Profile changed. Refresh Settings.")
            if action in ("create", "duplicate"):
                if len(rows) >= 128:
                    raise ValueError("Profile limit reached.")
                identifier = uuid.uuid4().hex
            old = previous.get("credential_ref") if action in ("edit", "delete") else None
            row = {}
            models = {}
            if action == "duplicate":
                row = {k: v for k, v in previous.items() if k != "credential_ref"}
                row["label"] = row["label"][:121] + " (copy)"
                if kind == "native":
                    models = {model["id"]: model["revision"] for model in self.native.catalog()["models"]}
            elif action != "delete":
                if kind in ("api", "audio"):
                    row = (audio_profile if kind == "audio" else api_profile)(value.get("profile"))
                    if old and _binding(identifier, previous) == _binding(identifier, row):
                        row["credential_ref"] = old
                else:
                    profile = _fields(value.get("profile"), {"label", "model_id", "model_revision", "options"})
                    label = _text(profile.get("label"), 128)
                    native = self.native.resolve(profile.get("model_id"), profile.get("options", {}))
                    if native["revision"] != profile.get("model_revision"):
                        raise AgentBusy("Local model changed. Refresh Settings.")
                    row = {
                        "label": label,
                        "model": native["model"],
                        "model_id": native["id"],
                        "model_revision": native["revision"],
                        "options": native["options"],
                    }
                    models[native["id"]] = native["revision"]
            new = None
            if "secret" in value:
                key = value["secret"]
                if row["auth"]["mode"] == "none" or not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,8192}", key):
                    raise ValueError("Invalid key or authentication mode.")
                row["credential_ref"] = uuid.uuid4().hex
                path = self._key(row["credential_ref"])
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                new = path
            try:
                if new:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write((_binding(identifier, row) + "\n" + key).encode("ascii"))
                        stream.flush()
                        os.fsync(stream.fileno())
                if row:
                    row["revision"] = uuid.uuid4().hex
                save_workbench_preferences(self.directory, {kind: {"profiles": {identifier: row or None}}}, expected_profiles=rows)
            except BaseException:
                if new:
                    new.unlink(missing_ok=True)
                raise
            if old and old != row.get("credential_ref"):
                self._key(old).unlink(missing_ok=True)
            return {"profile": self._public(kind, identifier, row, models)} if row else {}

    def resolve(self, options: Dict[str, Any]) -> Dict[str, Any]:
        """Freeze one exact selection. Never substitute a different model or destination."""
        selection = self._resolve_profile(options)
        if "effort" in options:
            effort = options["effort"]
            if options["agent"] == "api":
                if effort not in API_EFFORTS:
                    raise ValueError("Choose a supported API reasoning effort.")
                selection["generation"] = {**selection["generation"], "reasoning_effort": effort}
            else:
                if effort not in ("on", "off") or type(selection["options"].get("thinking")) is not bool:
                    raise ValueError("Choose a supported local Thinking setting.")
                selection["options"] = {**selection["options"], "thinking": effort == "on"}
        return selection

    def _resolve_profile(self, options: Dict[str, Any]) -> Dict[str, Any]:
        """Check the submitted revision and settings before applying any role override."""
        kind, identifier, revision = options["agent"], options["selection_id"], options["revision"]
        with self.lock:
            row = self._rows(kind).get(identifier)
            if not row:
                raise ValueError("Profile unavailable. Select another profile.")
            if row["revision"] != revision:
                raise AgentBusy("Profile changed. Refresh Settings and generate again.")
            if kind == "native":
                native = self.native.resolve(row["model_id"], row["options"])
                if native["revision"] != row["model_revision"]:
                    raise ValueError("Local model changed. Select it again.")
                return native
            result = _saved_remote(kind, row)
            result.update(id=identifier, revision=revision, credential_ref=row.get("credential_ref", ""))
            if result["auth"]["mode"] != "none":
                ref = result["credential_ref"]
                if not ref or self._key(ref).is_symlink() or not self._key(ref).is_file():
                    raise ValueError("Set the API key for this destination in Settings.")
            return result
