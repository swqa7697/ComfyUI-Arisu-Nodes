"""Versioned document selection for one self-contained Workbench guide."""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from ..common.core import relative_path
from .agent_instructions import STAGES
from .core import h3_json

MANIFEST = "workbench.json"
DOCUMENT_LIMIT = 1024 * 1024


def open_document(name: str, flags: int) -> int:
    """Open a guide file without following a leaf symlink or blocking on a FIFO."""
    return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _paths(values: Any) -> List[str]:
    """Validate every declaration, including paths for inactive tasks."""
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ValueError("Expected a list of document paths in workbench.json.")
    paths = []
    for value in values:
        try:
            name = relative_path(value)
            # Do not silently select another file by trimming or simplifying a declaration.
            if (
                name != value.replace("\\", "/").removeprefix("./")
                or not name.isprintable()
                or re.search(r"%[\da-fA-F]{2}", name)
                or any(part.startswith("~") for part in name.split("/"))
                or Path(name).suffix.lower() not in (".md", ".txt")
            ):
                raise ValueError
        except ValueError:
            raise ValueError("Use plain relative .md or .txt paths inside the selected guide in workbench.json.") from None
        paths.append(name)
    return paths


@dataclass(frozen=True)
class GuideManifest:
    """A validated workbench.json and the exact bytes to freeze with the guide."""

    raw: bytes
    common: List[str]
    tasks: Dict[str, List[str]]
    conditions: Dict[str, List[str]]

    def declared(self) -> Set[str]:
        """Include all possible assignments when staging before the Director chooses segments."""
        names = {"SKILL.md", *self.common}
        for group in (*self.tasks.values(), *self.conditions.values()):
            names.update(group)
        return names

    def select(self, stage: str, context: Dict[str, Any]) -> List[str]:
        """Select the required documents in reading order for just this assignment."""
        names = ["SKILL.md", *self.common, *self.tasks.get(stage, [])]
        # An empty original still has a revision scope. A planned overlap can lack footage.
        if stage == "write" and "original_prompt" in context["director"]:
            names.extend(self.conditions.get("revision", []))
        if context["motion"]["context_length"]:
            names.extend(self.conditions.get("motion_context", []))
        return list(dict.fromkeys(names))


def read_manifest(root: Path) -> Optional[GuideManifest]:
    """Use recursive references only when the guide has no root manifest."""
    path = root / MANIFEST
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    try:
        if not stat.S_ISREG(info.st_mode) or info.st_size > DOCUMENT_LIMIT:
            raise ValueError
        with open(path, "rb", opener=open_document) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError
            raw = source.read(DOCUMENT_LIMIT + 1)
        if len(raw) > DOCUMENT_LIMIT:
            raise ValueError
        data = h3_json(raw.decode("utf-8"))
    except (OSError, ValueError):
        raise ValueError("Invalid workbench.json. Use a regular UTF-8 JSON file up to 1 MiB with unique keys.") from None
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Unsupported workbench.json version. Use version 1.")
    if data.keys() - {"version", "common", "tasks", "conditions"}:
        raise ValueError("Unknown field in workbench.json.")
    tasks = data.get("tasks", {})
    conditions = data.get("conditions", {})
    if not isinstance(tasks, dict) or tasks.keys() - set(STAGES):
        raise ValueError("Invalid tasks in workbench.json.")
    if not isinstance(conditions, dict) or conditions.keys() - {"revision", "motion_context"}:
        raise ValueError("Invalid conditions in workbench.json.")
    return GuideManifest(
        raw,
        _paths(data.get("common", [])),
        {key: _paths(value) for key, value in tasks.items()},
        {key: _paths(value) for key, value in conditions.items()},
    )
