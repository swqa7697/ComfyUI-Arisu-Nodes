"""Fixed Docker entrypoint with fresh CLI state and stream-only generation."""

from __future__ import annotations

import importlib
import json
import os
import selectors
import signal
import subprocess
import sys
import tempfile
from typing import Any, Dict, Iterator, List, Tuple

from contract import (
    DIRECTOR_TASKS,
    MAX_TEXT,
    POLICY_REVISION,
    DirectorBudgetError,
    DirectorResponseError,
    WorkbenchResponseError,
    context,
    final_response,
    read_text,
)
from events import (
    ActivityStream,
    EventValidationError,
    ProviderNotice,
    ProviderResultError,
    activity_entry,
    check_policy_hook,
    diagnostic,
    reports_token_limit,
)
from gate import AUDIT
from runtime import Runtime, stop_on_signal

BASIC = ("low", "medium", "high")
TASKS = {
    "prompt": "Plan and write one standalone H3 clip. Return its complete prompt in one text fence.",
    "plan": "Design the film and assign a writer to each segment. Return only the design in one json fence using director.schema.",
    "refine": "Redesign only the selected segment. Return the design and suggestions in one json fence using director.schema.",
    "revise": "Plan the requested changes to director.targets in film order. Return one json fence using director.schema.",
    "review": "Check the revised film against the revision plan. Return one json fence using director.schema.",
    "write": "Write the assigned segment only. Use stable library tags. Return its complete H3 prompt in one text fence.",
}
EVENT_LIMIT = 1024 * 1024
STREAM_LIMIT = 16 * 1024 * 1024


def adapter_for(agent: str) -> Any:
    if agent not in ("codex", "grok"):
        raise ValueError("unsupported agent")
    return importlib.import_module("agents." + agent + ".adapter")


def audit() -> List[Dict[str, Any]]:
    """Read bounded hook decisions; any denial invalidates the entire generation."""
    try:
        text = read_text(AUDIT)
    except FileNotFoundError:
        return []
    records = [json.loads(line) for line in text.splitlines()]
    if any(record.get("allowed") is not True for record in records):
        raise ValueError(
            "agent attempted an action outside the Workbench policy: " + json.dumps([r for r in records if not r.get("allowed")])
        )
    return records


def pipe_lines(process: subprocess.Popen, agent: str) -> Iterator[Tuple[str, bytes]]:
    """Drain ready pipe bytes without TextIO read-ahead or blocking on partial lines."""
    selector = selectors.DefaultSelector()
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    total = 0
    try:
        selector.register(process.stdout, selectors.EVENT_READ, "stdout")
        selector.register(process.stderr, selectors.EVENT_READ, "stderr")
        while selector.get_map():
            for key, _mask in selector.select(timeout=0.2):
                chunk = os.read(key.fd, 65536)
                total += len(chunk)
                if total > STREAM_LIMIT:
                    raise ValueError("agent event exceeds limit")
                if not chunk:
                    selector.unregister(key.fileobj)
                buffer = buffers[key.data]
                # A Grok event can wrap multiple full, JSON-escaped MCP results.
                limit = STREAM_LIMIT if agent == "grok" and key.data == "stdout" else EVENT_LIMIT
                parts = chunk.split(b"\n")
                for index, part in enumerate(parts):
                    buffer.extend(part)
                    if len(buffer) > limit:
                        raise ValueError("agent event exceeds limit")
                    if index < len(parts) - 1 or (not chunk and buffer):
                        yield key.data, bytes(buffer)
                        buffer.clear()
            # Keep policy audits running even when both pipes are idle.
            yield "", b""
    finally:
        selector.close()


def _check_director_result(content: str, director: Dict[str, Any]):
    """Separate director responses from writer prompts before host validation."""
    try:
        payload = json.loads(content)
    except (ValueError, RecursionError):
        raise DirectorResponseError("json") from None
    if not isinstance(payload, dict):
        raise DirectorResponseError("structure")
    stage = director["task"]
    if stage == "review":
        if not isinstance(payload.get("checks"), list) or set(payload) != {"version", "checks", "corrections", "suggestions"}:
            raise DirectorResponseError("structure")
        return
    segments = [payload.get("segment")] if stage == "refine" else payload.get("segments")
    if not isinstance(segments, list) or not segments or not all(isinstance(s, dict) and "prompt" not in s for s in segments):
        raise DirectorResponseError("structure")
    if stage == "revise":
        if [segment.get("id") for segment in segments] != director["targets"] or any("skill" in s for s in segments):
            raise DirectorResponseError("structure")
        return
    writers = {row["id"] for row in director["writing_skills"]}
    for segment in segments:
        skill = segment.get("skill")
        if not isinstance(skill, str) or skill not in writers:
            raise DirectorResponseError("skill")


def generate(agent: str, options: Dict[str, Any]):
    """Validate tools and final output while supervising the native CLI process."""
    model, effort = options.get("model"), options.get("effort", "")
    if not isinstance(model, str) or not model or model.startswith("-") or len(model) > 160 or effort not in ("", *BASIC):
        raise ValueError("invalid model selection")
    adapter = adapter_for(agent)
    details = adapter.inspect()
    if details.get("policy_revision") != POLICY_REVISION or not details.get("policy_ready"):
        raise ValueError("agent policy is incompatible; update its image")
    command_options = {}
    window = options.get("context_window")
    if window is not None:
        selected = next((item for item in details.get("models", []) if item["id"] == model), {}) if agent == "grok" else {}
        if type(window) is not int or window <= 0 or window not in selected.get("context_windows", []):
            raise ValueError("context window is unavailable for the selected model")
        command_options["context_window"] = window
    manifest = context()
    director = manifest.get("director")
    stage = director["task"] if director else "prompt"
    design = stage in DIRECTOR_TASKS
    prompt = (
        "Use Workbench MCP to read get_context and every guide_documents entry with read_skill. "
        + TASKS[stage]
        + "\nAttachment identity index (image order is one-based):\n"
        + json.dumps(manifest["assets"], ensure_ascii=False)
    )
    final = ""
    completed = False
    # Codex reads text from stdin to avoid the per-argument limit on large note sets.
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as prompt_input:
        prompt_input.write(prompt)
        prompt_input.seek(0)
        process = subprocess.Popen(
            adapter.command(model, effort, prompt, manifest["assets"], **command_options),
            stdin=prompt_input,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            # Grok otherwise spills MCP replies above 20,000 bytes to a session file.
            env={**os.environ, "GROK_MAX_MCP_OUTPUT_BYTES": str(MAX_TEXT)} if agent == "grok" else None,
            text=True,
            start_new_session=True,
        )
    private_tools = any("audio_analysis" in entry for entry in manifest.get("references", []))
    display = ActivityStream(private_tools=private_tools)
    lines = pipe_lines(process, agent)
    pending_failure = ""
    event = None
    try:
        for source, raw in lines:
            if not source:
                audit()
                for rendered in display.flush(agent):
                    print(rendered, flush=True)
                continue
            line = raw.decode("utf-8")
            if source == "stderr":
                adapter.check_stderr(line)
                check_policy_hook(line)
                # Native diagnostics can echo MCP results. Always validate them,
                # even when the current assignment prevents forwarding them.
                if not private_tools:
                    print("[cli] " + line.rstrip().replace("\r", " "), flush=True)
                continue
            event = None
            try:
                event = json.loads(line)
                if completed:
                    raise EventValidationError("Agent emitted events after completion")
                if not isinstance(event, dict):
                    raise EventValidationError("Malformed agent event envelope")
                if len(raw) > EVENT_LIMIT:
                    # Only Grok stdout can pass the pipe's ordinary frame limit.
                    adapter.check_large_tool_result(event, len(raw), EVENT_LIMIT)
                if director and agent == "grok" and event.get("type") in ("error", "turn.failed") and reports_token_limit(event):
                    raise DirectorBudgetError("Director task exceeded the provider context or output budget")
                value = adapter.event(event)
                if isinstance(value, ProviderNotice):
                    print(activity_entry("progress", value.text), flush=True)
                    continue
                rendered = display.render(event, agent)
            except ProviderResultError as error:
                # Codex may supply a more specific cause in turn.failed. Retain
                # a standalone error if the stream ends without that final frame.
                if agent == "codex" and event["type"] == "error":
                    if not pending_failure or str(error) != "execution":
                        pending_failure = str(error)
                    continue
                if pending_failure and str(error) == "execution":
                    raise ProviderResultError(pending_failure) from None
                raise
            except DirectorBudgetError:
                raise
            except (ValueError, TypeError, AttributeError, KeyError) as error:
                reason = str(error) if isinstance(error, EventValidationError) else "Provider event rejected or malformed"
                print(diagnostic(event, agent, details.get("version"), reason), flush=True)
                raise ValueError(reason) from None
            if rendered is not None:
                print(rendered, flush=True)
            completed = adapter.is_complete(event)
            if value is not None:
                final = value
        status = process.wait()
        if pending_failure:
            event = {"type": "error"}
            raise ProviderResultError(pending_failure)
        if status or not completed:
            if agent == "codex":
                event = {"exit_code": status}
                raise ProviderResultError("execution" if completed else "incomplete")
            raise ValueError("agent execution failed")
        if not final.strip():
            raise ProviderResultError("empty_response")
        content = final_response(final, design=design)
        records = audit()
        read = {r["arguments"].get("path") for r in records if r["tool"] == "read_skill" and not r.get("missing_document")}
        if not any(r["tool"] == "get_context" for r in records) or not read.issuperset(manifest["guide_documents"]):
            if director:
                raise DirectorResponseError("skill_unread")
            raise WorkbenchResponseError("skill_unread")
        if design:
            _check_director_result(content, director)
        label = "json" if design else "text"
        # Keep a trailing CR in the draft distinct from the closing line break.
        newline = "\r\n" if content.endswith("\r") else "\n"
        final = f"```{label}\n{content}{newline}```"
        print("ARISU_AUDIT " + json.dumps(records), flush=True)
        print("ARISU_RESULT " + json.dumps({"final": final}, ensure_ascii=False), flush=True)
    except ProviderResultError as error:
        record = diagnostic(event, agent, details.get("version"), agent.capitalize() + " result details", kind="details", failure=error)
        print(record, flush=True)
        raise
    finally:
        lines.close()
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        process.stdout.close()
        process.stderr.close()


def main():
    """Dispatch fixed actions; never execute a user-supplied command."""
    agent, action = sys.argv[1:3]
    adapter = adapter_for(agent)
    signal.signal(signal.SIGTERM, stop_on_signal)
    with Runtime(agent) as runtime:
        if action in ("inspect", "check"):
            print(json.dumps(adapter.inspect()))
        elif action in ("login", "logout"):
            result = subprocess.call(adapter.management(action))
            if action == "logout" and result == 0:
                runtime.stop.set()
                runtime.thread.join()
                (runtime.auth / "auth.json").unlink(missing_ok=True)
            raise SystemExit(result)
        elif action == "generate":
            try:
                generate(agent, json.loads(sys.stdin.buffer.read(65536)))
            except ProviderResultError as error:
                print("ARISU_" + agent.upper() + "_ERROR " + str(error), flush=True)
                raise SystemExit(1) from None
            except WorkbenchResponseError as error:
                print("ARISU_WORKBENCH_ERROR " + str(error), flush=True)
                raise SystemExit(1) from None
            except DirectorBudgetError:
                print('ARISU_DIRECTOR_ERROR {"reason": "budget"}', flush=True)
                raise
            except DirectorResponseError as error:
                print("ARISU_DIRECTOR_ERROR " + json.dumps({"reason": error.reason}), flush=True)
                raise
        else:
            raise ValueError("unsupported action")


if __name__ == "__main__":
    main()
