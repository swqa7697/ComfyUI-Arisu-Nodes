"""Fixed Docker operations for the Workbench's shared, administrator-owned agents."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..common.paths import read_configuration, save_workbench_preferences
from .core import AGENT_IDS, BASIC_EFFORTS

logger = logging.getLogger(__name__)
ASSETS = Path(__file__).resolve().parents[3] / "assets" / "prompt_workbench"
BASE_IMAGE = "python:3.13-slim-trixie"
LABEL = "org.arisu.workbench.instance"
PROVIDER_LABEL = "org.arisu.workbench.provider"
IMAGE_SOURCE_LABEL = "org.arisu.workbench.source"
POLICY_REVISION = 7
MAX_OUTPUT = 2 * 1024 * 1024
MAX_LOG_LINE = 1024 * 1024
MAX_OPERATION_LOG = 16 * 1024 * 1024
PROVIDER_FAILURES = {
    "turn_limit": "{provider} reached its limit on the number of turns for this request.",
    "structured_output": "{provider} exhausted its attempts to produce structured output.",
    "token_limit": "{provider} reached its context or output token limit. Shorten the request or reduce the requested output.",
    "refusal": "{provider} declined to complete this request.",
    "cancelled": "{provider} reported that generation was cancelled.",
    "auth": "{provider} requires authentication. Use Login in {provider} agent settings.",
    "usage_limit": "{provider} reported that the account has reached its usage limit.",
    "rate_limit": "{provider} rate-limited the request. Try again later.",
    "unavailable": "The {provider} service is temporarily unavailable. Try again later.",
    "timeout": "The {provider} request timed out. Try generating again.",
    "connection": "The connection to {provider} failed. Check connectivity and try again.",
    "empty_response": "{provider} returned an empty response. Try generating again.",
    "incomplete": "{provider} stopped before confirming that generation completed. See Generation Activity for details.",
    "execution": "{provider} reported an execution failure. See {provider} result details in Generation Activity.",
}
GROK_FAILURES = {
    **PROVIDER_FAILURES,
    "permission": "{provider} denied access to this request. Workbench could not identify the specific restriction.",
    "content_policy": "{provider} blocked this request under its content policy. Review the brief, attached media and skill text.",
    "subscription": "The selected model requires a Grok subscription. Check your plan or select another model.",
    "model_access": "{provider} reported that your account cannot use the selected model. Select a model available to your account.",
    "model_not_found": "{provider} could not find the selected model. Refresh the model list and select an available model.",
    "bad_request": "{provider} rejected the request. Check the model settings and attached media.",
    "request_size": "{provider} rejected the request because it was too large. Shorten the brief or reduce the attached media.",
    "http_error": "{provider} rejected the request. See the HTTP status in {provider} result details in Generation Activity.",
    "invalid_response": "{provider} could not decode the service response. Try generating again.",
    "no_details": "{provider} reported an execution failure without a specific cause. Try generating again.",
    "execution": "Grok reported an unrecognized error. Workbench hid the original message to protect private inputs.",
}


class AgentBusy(ValueError):
    """An agent operation already owns the service."""


class AgentExitError(ValueError):
    """The supervised process exited with a nonzero status."""


class AgentUpdateRequired(ValueError):
    """The installed agent image must be rebuilt for this Workbench."""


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


def _supports_context_window(agent: str, model: Dict[str, Any], size: Any) -> bool:
    return agent == "grok" and type(size) is int and size > 0 and size in model.get("context_windows", [])


def image_source_digest(agent: str) -> str:
    """Fingerprint the build recipe and the local files it uses for this provider."""
    if agent not in AGENT_IDS:
        raise ValueError("unsupported agent")
    provider = ASSETS / "agents" / agent
    # Match Dockerfile COPY inputs. Writing skills are mounted separately for each job.
    paths = [
        ASSETS / "Dockerfile",
        ASSETS / ".dockerignore",
        ASSETS / "instructions.txt",
        ASSETS / "agents" / "__init__.py",
        provider / "install.sh",
        *ASSETS.glob("*.py"),
        *provider.glob("*.py"),
        *provider.glob("*.toml"),
    ]
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(ASSETS).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


class DockerAgents:
    """Manage only this installation's labelled images, volumes and containers."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.namespace = "arisu-workbench-" + hashlib.sha256(str(directory).encode()).hexdigest()[:12]
        self.guard = threading.Lock()
        self.discovery = threading.RLock()
        self.stopping = threading.Event()
        self.logs: List[str] = []
        self.log_lock = threading.Lock()
        self.log_bytes = 0
        self.log_items: Dict[Tuple[str, str], Dict[str, str]] = {}
        self.log_session: Dict[str, Any] = {}
        self.operation: Optional[Dict[str, Any]] = None
        self.preferences: Dict[str, Any] = {}
        self._status: Dict[str, Any] = {}
        self._checked = 0.0
        try:
            config = read_configuration(directory)
            data = config.get("workbench", {})
            if not isinstance(data, dict):
                raise ValueError("invalid Workbench preferences")  # noqa: TRY004 - invalid JSON data
            self.preferences = {key: value for key, value in data.items() if key in AGENT_IDS and isinstance(value, dict)}
        except (OSError, UnicodeError, ValueError):
            logger.warning("Unable to read Workbench preferences from config.arisu.jsonc")

    def image(self, agent: str) -> str:
        """Return the fixed provider image name."""
        if agent not in AGENT_IDS:
            raise ValueError("unsupported agent")
        return self.namespace + "-" + agent + ":current"

    def volume(self, agent: str) -> str:
        """Return a dedicated provider authentication volume."""
        self.image(agent)
        return self.namespace + "-" + agent + "-auth"

    def command(self, args: List[str], timeout: int = 30, check: bool = True, data: Optional[str] = None) -> str:
        """Execute a fixed argv with a bounded lifetime and captured output."""
        result = subprocess.run(["docker", *args], input=data, text=True, capture_output=True, timeout=timeout, check=False)
        if check and result.returncode:
            logger.warning("Workbench Docker operation failed: %s", result.stderr[-4000:])
            raise ValueError("Docker operation failed; see the server log")
        if len(result.stdout) > MAX_OUTPUT:
            raise ValueError("Docker response exceeds limit")
        return result.stdout

    def owned(self, kind: str, name: str) -> bool:
        """Require this install's label before acting on an existing resource."""
        try:
            data = json.loads(self.command([kind, "inspect", name], check=False))
            if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
                return False
            labels = data[0].get("Labels") if kind == "volume" else data[0].get("Config", {}).get("Labels")
            return (labels or {}).get(LABEL) == self.namespace
        except (OSError, ValueError, subprocess.SubprocessError):
            return False

    def build_args(self, agent: str, tag: str) -> List[str]:
        """Build from the same provider inputs that discovery and generation expect."""
        return [
            "--label",
            LABEL + "=" + self.namespace,
            "--label",
            PROVIDER_LABEL + "=" + agent,
            "--label",
            IMAGE_SOURCE_LABEL + "=" + image_source_digest(agent),
            "--build-arg",
            "AGENT=" + agent,
            "-t",
            tag,
            str(ASSETS),
        ]

    def require_current_image(self, agent: str, image: Optional[str] = None):
        """Check the image without running its entrypoint, including for pre-fingerprint installs."""
        inspection = self.command(["image", "inspect", image or self.image(agent)])
        try:
            (details,) = json.loads(inspection)
            labels = details["Config"].get("Labels") or {}
            policy, source = labels.get("org.arisu.workbench.policy"), labels.get(IMAGE_SOURCE_LABEL)
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise ValueError("Could not inspect the Workbench agent image.") from error
        if policy != str(POLICY_REVISION) or source != image_source_digest(agent):
            raise AgentUpdateRequired(f"The {agent.capitalize()} image is out of date. Select Update CLI in Agent settings.")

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

    def run_args(self, agent: str, name: str, image: Optional[str] = None) -> List[str]:
        """Apply the same isolation to discovery, login and generation."""
        return [
            "run",
            "--rm",
            "-i",
            "--name",
            name,
            "--label",
            LABEL + "=" + self.namespace,
            "--label",
            PROVIDER_LABEL + "=" + agent,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "1000:1000",
            "--cpus",
            "2",
            "--memory",
            "2g",
            "--pids-limit",
            "128",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=512m,mode=1777",
            "--tmpfs",
            "/home/agent:rw,nosuid,nodev,size=256m,uid=1000,gid=1000",
            "--mount",
            "type=volume,src=" + self.volume(agent) + ",dst=/auth",
            "--log-opt",
            "max-size=5m",
            "--log-opt",
            "max-file=2",
            *(["--entrypoint", "python"] if image == BASE_IMAGE else []),
        ]

    def invoke(self, agent: str, action: str, timeout: int = 45, image: Optional[str] = None) -> Dict[str, Any]:
        """Run the provider adapter and decode its single status result."""
        name = self.namespace + "-check-" + uuid.uuid4().hex
        try:
            text = self.command([*self.run_args(agent, name), image or self.image(agent), agent, action], timeout)
            return json.loads(text)
        finally:
            if self.owned("container", name):
                self.command(["rm", "-f", name], check=False)

    def status(self, refresh: bool = False) -> Dict[str, Any]:
        """Report Docker readiness without installing anything automatically."""
        if not refresh and self._checked > time.monotonic() - 15:
            return {**self._status, "operation": self.operation}
        if not self.discovery.acquire(blocking=False):
            return {**self._status, "operation": self.operation}
        if not self.guard.acquire(blocking=False):
            self.discovery.release()
            return {**self._status, "operation": self.operation}
        result: Dict[str, Any] = {"docker": False, "agents": {}}
        try:
            if not shutil.which("docker"):
                return result
            self.command(["info", "--format", "{{.OSType}}"], timeout=5)
            result["docker"] = True
            for agent in AGENT_IDS:
                info: Dict[str, Any] = {"installed": self.owned("image", self.image(agent)), "ready": False, "models": []}
                if info["installed"]:
                    try:
                        self.require_current_image(agent)
                        if self.owned("volume", self.volume(agent)):
                            info.update(self.invoke(agent, "inspect"))
                            info["ready"] = bool(
                                info.get("authenticated")
                                and (info.get("policy_ready") and info.get("policy_revision") == POLICY_REVISION)
                                and info.get("models")
                            )
                    except AgentUpdateRequired as error:
                        info.update(update_required=True, error=str(error))
                    except (ValueError, OSError, subprocess.SubprocessError):
                        info["error"] = "Agent discovery failed; inspect logs or update the image."
                choice = self.preferences.get(agent, {})
                models = info.get("models", [])
                model = next((m for m in models if m["id"] == choice.get("model")), None)
                model = model or next((m for m in models if m.get("default")), None) or next(iter(models), None)
                if model:
                    efforts = model.get("efforts", [])
                    effort = choice.get("effort")
                    info["selection"] = {
                        "model": model["id"],
                        "effort": effort if effort in efforts else "medium" if "medium" in efforts else next(iter(efforts), ""),
                    }
                    window = choice.get("context_window")
                    if choice.get("model") == model["id"] and _supports_context_window(agent, model, window):
                        info["selection"]["context_window"] = window
                result["agents"][agent] = info
        except (OSError, ValueError, subprocess.SubprocessError):
            result["error"] = "Docker is unavailable to the ComfyUI server."
        finally:
            self._status, self._checked = result, time.monotonic()
            self.guard.release()
            self.discovery.release()
        return {**result, "operation": self.operation}

    def configure(self, agent: str, model: str, effort: str, context_window: Optional[int] = None):
        """Persist validated preferences outside workflow state."""
        with self.discovery:
            info = self.status()["agents"].get(agent, {})
            selected = next((item for item in info.get("models", []) if item["id"] == model), None)
            if selected is None or effort not in selected.get("efforts", []) + ([""] if not selected.get("efforts") else []):
                raise ValueError("unsupported model or effort")
            if effort and effort not in BASIC_EFFORTS:
                raise ValueError("unsupported reasoning effort")
            if context_window is not None and not _supports_context_window(agent, selected, context_window):
                raise ValueError("unsupported context window for this model")
            preferences: Dict[str, Any] = {"model": model, "effort": effort}
            if agent == "grok":
                preferences["context_window"] = context_window
            save_workbench_preferences(self.directory, {agent: preferences})
            self.preferences[agent] = preferences
            self._checked = 0

    def stream(
        self,
        args: List[str],
        deadline: float,
        cancelled: threading.Event,
        name: Optional[str] = None,
        data: Optional[str] = None,
        receive: Optional[Callable[[str], None]] = None,
    ):
        """Reap the real Docker child/container before returning or releasing guards."""
        process = subprocess.Popen(["docker", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        errors: List[BaseException] = []

        def read():
            try:
                total = 0
                while line := process.stdout.readline(MAX_LOG_LINE + 1):
                    size = len(line.encode("utf-8"))
                    if size > MAX_LOG_LINE:
                        # A single Grok user event can contain multiple full MCP
                        # results, including JSON escaping around each document.
                        if args[-2:] != ["grok", "generate"] or not line.startswith("ARISU_ACTIVITY "):
                            raise ValueError("operation log exceeds limit")
                        if len(line) == MAX_LOG_LINE + 1 and not line.endswith("\n"):
                            rest = process.stdout.readline(MAX_OPERATION_LOG - size + 1)
                            size += len(rest.encode("utf-8"))
                            line += rest
                        if size > MAX_OPERATION_LOG:
                            raise ValueError("operation log exceeds limit")
                        try:
                            _activity_entries(line, large_grok_results=True)
                        except (ValueError, RecursionError):
                            raise ValueError("operation log exceeds limit") from None
                    if receive:
                        receive(line)
                    if not line.startswith(
                        ("ARISU_RESULT ", "ARISU_AUDIT ", "ARISU_GROK_ERROR ", "ARISU_CODEX_ERROR ", "ARISU_WORKBENCH_ERROR ")
                    ):
                        size = self.log(line.rstrip("\r\n"))
                    # Count new log content, not repeated full-text activity
                    # snapshots. Audits and final results retain their raw bound.
                    total += size
                    if total > MAX_OPERATION_LOG:
                        raise ValueError("operation log exceeds limit")
            except (ValueError, OSError, KeyError, TypeError) as error:
                errors.append(error)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            if data:
                process.stdin.write(data)
            process.stdin.close()
            while process.poll() is None:
                if errors:
                    break
                if cancelled.wait(0.1):
                    raise ValueError("operation cancelled")
                if time.monotonic() >= deadline and process.poll() is None:
                    raise TimeoutError("Docker operation timed out")
            reader.join(timeout=5)
            if errors:
                if str(errors[0]).startswith("operation log exceeds"):
                    raise ValueError("operation log exceeds limit; stopped without truncating earlier output") from None
                raise ValueError("operation output could not be read")
            if process.returncode:
                raise AgentExitError("agent operation failed; open logs for details")
        finally:
            if name and self.owned("container", name):
                # Give the runner time to reap the CLI and persist credential rotation.
                self.command(["stop", "--time", "5", name], timeout=10, check=False)
                self.command(["rm", "-f", name], check=False)
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            reader.join(timeout=5)
            process.stdout.close()

    def manage(self, agent: str, action: str, reserved: bool = False):
        """Build/login/update/remove through explicit settings actions only."""
        self.image(agent)
        if action not in ("build", "update", "login", "logout", "remove"):
            raise ValueError("unsupported management action")
        if not reserved and not self.guard.acquire(blocking=False):
            raise AgentBusy("Workbench is busy")
        self.operation = {"agent": agent, "action": action, "state": "running"}
        try:
            self.begin_logs(agent, action)
            self.log("[" + agent + "] " + action)
            if action in ("build", "update"):
                candidate = self.namespace + "-" + agent + ":candidate"
                existing = self.command(["image", "ls", "--format", "{{.Repository}}:{{.Tag}}"]).splitlines()
                for name in (candidate, self.image(agent)):
                    if name in existing and not self.owned("image", name):
                        raise ValueError("agent image name is already in use")
                self.stream(
                    ["build", "--pull", "--no-cache", "--progress=plain", *self.build_args(agent, candidate)],
                    time.monotonic() + 1800,
                    self.stopping,
                )
                if not self.owned("volume", self.volume(agent)):
                    # Refuse an existing unowned name before creating a managed volume.
                    existing = self.command(["volume", "ls", "--format", "{{.Name}}"])
                    if self.volume(agent) in existing.splitlines():
                        raise ValueError("authentication volume name is already in use")
                    self.command(["volume", "create", "--label", LABEL + "=" + self.namespace, self.volume(agent)])
                self.log("Docker build completed. Validating candidate image policy...")
                try:
                    self.require_current_image(agent, image=candidate)
                    self.invoke(agent, "check", image=candidate)
                except (ValueError, OSError, subprocess.SubprocessError):
                    self.log("Candidate image validation failed; see the server log for details.")
                    raise
                self.log("Candidate image policy verified. Activating image...")
                self.command(["tag", candidate, self.image(agent)])
                self.command(["image", "rm", candidate])
                self.log("Agent image activated.")
            elif action == "remove":
                # Include retired image IDs after updates, never Docker-wide prune.
                filters = ["--filter", "label=" + LABEL + "=" + self.namespace, "--filter", "label=" + PROVIDER_LABEL + "=" + agent]
                for identifier in self.command(["ps", "-aq", *filters]).splitlines():
                    if self.owned("container", identifier):
                        self.command(["rm", "-f", identifier])
                retired = self.command(["image", "ls", "-q", *filters]).splitlines()
                for kind, name in (
                    ("image", self.image(agent)),
                    ("image", self.namespace + "-" + agent + ":candidate"),
                    ("volume", self.volume(agent)),
                ):
                    if self.owned(kind, name):
                        self.command([kind, "rm", name])
                for identifier in set(retired):
                    if self.owned("image", identifier):
                        self.command(["image", "rm", identifier])
                save_workbench_preferences(self.directory, {agent: {}})
                self.preferences.pop(agent, None)
                self._checked = 0
            else:
                if not self.owned("image", self.image(agent)) or not self.owned("volume", self.volume(agent)):
                    raise ValueError("build this agent first")
                self.require_current_image(agent)
                name = self.namespace + "-" + action + "-" + uuid.uuid4().hex
                self.stream([*self.run_args(agent, name), self.image(agent), agent, action], time.monotonic() + 600, self.stopping, name)
            self.operation["state"] = "complete"
        except Exception as error:
            logger.exception("Workbench management failed")
            self.operation["state"] = "failed"
            if isinstance(error, AgentUpdateRequired):
                self.operation["error"] = str(error)
            elif isinstance(error, ValueError) and str(error).startswith("operation log exceeds"):
                self.operation["error"] = "Operation output exceeded its limit; stopped without truncating earlier logs."
            else:
                self.operation["error"] = "Operation failed; see the logs."
            raise
        finally:
            self.finish_logs(self.operation["state"])
            self._checked = 0
            self.guard.release()

    def generate(
        self, agent: str, inputs: Path, skill: Path, selection: Dict[str, Any], cancelled: threading.Event, deadline: float
    ) -> str:
        """Run a single agent with only the prepared job and selected skill mounted."""
        self.require_current_image(agent)
        name = self.namespace + "-generate-" + uuid.uuid4().hex
        result: List[str] = []
        incomplete = False
        response_error = ""
        error_marker = "ARISU_" + agent.upper() + "_ERROR "

        def receive(line: str):
            nonlocal incomplete, response_error
            if line.startswith(error_marker):
                reason = line.removeprefix(error_marker).strip()
                failures = GROK_FAILURES if agent == "grok" else PROVIDER_FAILURES
                response_error = failures.get(reason, PROVIDER_FAILURES["execution"]).format(provider=agent.capitalize())
                self.log("[error] " + response_error)
            if line.startswith("ARISU_WORKBENCH_ERROR "):
                reason = line.removeprefix("ARISU_WORKBENCH_ERROR ").strip()
                response_error = {
                    "format": "Expected one nonempty fenced prompt. Use a text, markdown, or unlabeled fence. See the agent response in Generation Activity.",
                    "length": "The generated prompt exceeds the 65,536-character limit.",
                    "refused": "Workbench request refused by the prompt-only policy.",
                }.get(reason, "The Workbench response failed validation. See Generation Activity.")
                self.log("[error] " + response_error)
            if line.rstrip() == "ARISU_DIRECTOR_INCOMPLETE":
                incomplete = True
            if line.startswith("ARISU_DIRECTOR_ERROR "):
                reason = json.loads(line.removeprefix("ARISU_DIRECTOR_ERROR ")).get("reason")
                response_error = {
                    "format": "The Director response has an invalid format. Expected one JSON fence; text, markdown, or unlabeled fences are also accepted. See the agent response in the logs.",
                    "json": "The Director response contains incomplete or malformed JSON. See the agent response in the logs; a token limit has not been confirmed.",
                    "structure": "The Director response must contain a nonempty list of segment objects for a plan, or a segment object for a revision.",
                    "skill": "Each Director segment must name a writing skill from the catalog for this task.",
                    "skill_unread": "The Director agent did not read every writing skill selected in the draft.",
                    "budget": "The Director task exceeded the provider context/output limit or the host's 256 KiB response limit. See the logs for the reported limit.",
                }.get(reason, "The Director response failed validation. See the logs.")
            if line.startswith("ARISU_RESULT "):
                result.append(json.loads(line.removeprefix("ARISU_RESULT "))["final"])

        self.log("[job " + inputs.name + "] generating with " + agent)
        try:
            self.stream(
                [
                    *self.run_args(agent, name),
                    "--mount",
                    "type=bind,src=" + str(inputs) + ",dst=/inputs,readonly",
                    "--mount",
                    "type=bind,src=" + str(skill) + ",dst=/skill,readonly",
                    self.image(agent),
                    agent,
                    "generate",
                ],
                deadline,
                cancelled,
                name,
                json.dumps(selection),
                receive,
            )
        except AgentExitError:
            if not (response_error or incomplete):
                raise
        if response_error:
            raise ValueError(response_error)
        if incomplete:
            raise ValueError(
                "The Director response is incomplete or exceeds the single-task context or output budget. Shorten the brief or target runtime and try again."
            )
        if len(result) != 1:
            raise ValueError("agent did not return one final response")
        return result[0]

    def close(self):
        """Ask the owning workers to stop; no persistent log container is needed."""
        self.stopping.set()
