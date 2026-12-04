"""config/warp/loom_hints.yaml: what Loom needs that a WARP release does not say.

Hints never override a snapshot: a value the schema itself declares wins. A
missing file means no hints, which is fine for a release that declares
everything.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from apps.warp.core import paths

FORMAT = "loom-warp-hints/1"


class HintsError(ValueError):
    pass


def hints_path() -> Path:
    return paths.config_dir() / "loom_hints.yaml"


@lru_cache(maxsize=4)
def _read(path: Path, stamp: float) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if data.get("format") != FORMAT:
        raise HintsError(f"{path}: format must be {FORMAT}, not {data.get('format')!r}")
    return data


def load(path: Path | None = None) -> dict[str, Any]:
    path = path or hints_path()
    if not path.is_file():
        return {"format": FORMAT}
    return _read(path, path.stat().st_mtime)


def script_list(value: Any, where: str) -> tuple[str, ...]:
    """A list of script names, written as a YAML list or space-separated."""
    if value is None:
        return ()
    items = value.split() if isinstance(value, str) else list(value)
    names = tuple(str(item).removesuffix(".py") for item in items)
    if not all(names):
        raise HintsError(f"{where}: empty script name")
    return names
