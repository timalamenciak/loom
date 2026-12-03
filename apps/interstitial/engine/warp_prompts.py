"""Read `warp_mode_prompts.md`: named stages, each a system prompt, a user
template and an output schema, plus the file's prompt version.

The file is the single source of truth for what the WARP stages ask, as
`schema_test_mode_prompts.md` is for the CAMO stages. A missing stage, block or
version stops the run with a message naming what is wrong.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_PROMPTS = HERE / "warp_mode_prompts.md"
VERSION = re.compile(r"^Prompt version:\s*`([^`]+)`", re.MULTILINE)
STAGE = re.compile(r"^## Stage:\s*(\S+)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Stage:
    name: str
    system: str
    user: str
    schema: dict[str, Any]
    version: str

    @property
    def stage_version(self) -> str:
        return f"{self.version}#{self.name}"


@dataclass(frozen=True)
class WarpPrompts:
    path: Path
    version: str
    stages: dict[str, Stage]

    def stage(self, name: str) -> Stage:
        if name not in self.stages:
            raise KeyError(f"{self.path.name} has no '## Stage: {name}' section "
                           f"(found: {', '.join(self.stages) or 'none'})")
        return self.stages[name]


def _block(section: str, heading: str, where: str) -> str:
    found = re.search(rf"^### {re.escape(heading)}\s*$", section, re.MULTILINE)
    if not found:
        raise ValueError(f"{where}: no '### {heading}' block")
    fence = re.search(r"^```[a-z]*\s*\n(.*?)^```\s*$", section[found.end():], re.MULTILINE | re.DOTALL)
    if not fence:
        raise ValueError(f"{where}: '### {heading}' has no fenced block")
    return fence.group(1).rstrip("\n")


def parse(path: Path | str = DEFAULT_PROMPTS) -> WarpPrompts:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    version = VERSION.search(text)
    if not version:
        raise ValueError(f"{path.name}: no 'Prompt version: `...`' line")
    marks = list(STAGE.finditer(text))
    stages = {}
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        section = text[mark.end():end]
        name = mark.group(1)
        where = f"{path.name} stage {name}"
        try:
            schema = json.loads(_block(section, "Output schema", where))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{where}: the output schema is not JSON ({exc})") from exc
        stages[name] = Stage(name, _block(section, "System", where), _block(section, "User", where),
                             schema, version.group(1))
    return WarpPrompts(path, version.group(1), stages)


@lru_cache(maxsize=8)
def _cached(path: str, mtime: float) -> WarpPrompts:
    return parse(path)


def load(path: Path | str = DEFAULT_PROMPTS) -> WarpPrompts:
    """Parsed prompts, re-read when the file changes."""
    path = Path(path).resolve()
    return _cached(str(path), path.stat().st_mtime)
