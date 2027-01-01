"""Compile the image's six immutable CLI prompts and report their identities."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict

from contract import DIRECTOR_TASKS, contained_file, read_text

STAGES = ("prompt", *DIRECTOR_TASKS, "write")
COMPILED = Path("/opt/workbench/compiled")
# Grok passes the whole prompt in one argument. Stay below Linux's per-argument limit.
INSTRUCTION_LIMIT = 64 * 1024


def _read(path: Path) -> str:
    text = read_text(path, INSTRUCTION_LIMIT)
    if not text.strip() or "\x00" in text:
        raise ValueError("Empty or invalid Workbench instructions.")
    return text


def build(source: Path, destination: Path):
    """Build from packaged sources only. Never include a job's schema or guide."""
    if source.is_symlink():
        raise ValueError("Invalid instruction directory.")
    destination.mkdir()
    for stage in STAGES:
        sections = []
        for part in ("common", stage, "cli"):
            body = _read(contained_file(source, part + ".txt"))
            sections.append(body.replace("\r\n", "\n").replace("\r", "\n").strip("\n"))
        output = "a JSON object matching director.schema from get_context" if stage in DIRECTOR_TASKS else "the entire H3 prompt"
        label = "json" if stage in DIRECTOR_TASKS else "text"
        sections.append(
            f"For an allowed request, return {output} in exactly one nonempty code block.\n"
            f"Start with ```{label} and end with ``` on separate lines. Do not nest blocks or add text outside."
        )
        data = ("\n\n".join(sections) + "\n").encode()
        if len(data) > INSTRUCTION_LIMIT:
            raise ValueError("Compiled instructions exceed the size limit.")
        path = destination / (stage + ".txt")
        path.write_bytes(data)
        path.chmod(0o444)


def compiled_path(stage: str) -> Path:
    """Select the fixed, read-only file for an authorized assignment."""
    if stage not in STAGES or COMPILED.is_symlink():
        raise ValueError("Invalid Workbench instruction selection.")
    path = contained_file(COMPILED, stage + ".txt")
    if path.stat().st_mode & 0o222:
        raise ValueError("Writable Workbench instructions.")
    return path


def metadata() -> Dict[str, Dict[str, Any]]:
    """Measure the actual files in this image before the host approves any call."""
    result = {}
    for stage in STAGES:
        data = _read(compiled_path(stage)).encode()
        result[stage] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return result


if __name__ == "__main__":
    build(Path("/opt/workbench/instructions"), COMPILED)
