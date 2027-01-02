"""Bounded access to packaged system instructions, separate from selected guides."""

from __future__ import annotations

import os
import stat
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[3] / "assets" / "prompt_workbench"
STAGES = ("prompt", "plan", "refine", "revise", "review", "write")
CLI_PARTS = ("common", *STAGES, "cli")
INSTRUCTION_LIMIT = 64 * 1024


def read_part(assets: Path, part: str) -> bytes:
    """Read only a fixed source name. Keep original bytes for the Docker fingerprint."""
    if part not in (*CLI_PARTS, "direct"):
        raise ValueError("Unknown Workbench instruction.")
    directory = assets / "instructions"
    path = directory / (part + ".txt")
    try:
        if any(p.is_symlink() for p in (assets.parent, assets, directory, path)) or path.resolve() != path:
            raise ValueError
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError
            body = source.read(INSTRUCTION_LIMIT + 1)
        if len(body) > INSTRUCTION_LIMIT or b"\x00" in body or not body.decode("utf-8").strip():
            raise ValueError
    except (OSError, ValueError, RuntimeError):
        raise ValueError(f"Missing or invalid Workbench instructions for {part}.") from None
    return body


def direct_system(stage: str, output: str) -> str:
    """Join just the assigned task and the host-selected response format."""
    if stage not in STAGES:
        raise ValueError("Unknown Workbench task.")
    sections = []
    for part in ("common", stage, "direct"):
        text = read_part(ASSETS, part).decode("utf-8")
        sections.append(text.replace("\r\n", "\n").replace("\r", "\n").strip("\n"))
    return "\n\n".join([*sections, output.strip("\n")]) + "\n"
