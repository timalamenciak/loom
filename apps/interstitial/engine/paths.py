"""Where the engine's settings and runtime state live inside a Loom checkout.

Settings are config, not code (CLAUDE.md, principle 2): the model profiles
and the pinned WARP release sit in `config/interstitial/`, and the acquired
WARP snapshot under it. Papers and caches are runtime state and go under
`media/interstitial/`, which is Loom's media volume in Docker and gitignored
in a checkout. Each has an environment override, read when asked, so a test
or a deployment can move it without touching a tracked file.
"""

from __future__ import annotations

import os
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
LOOM_ROOT = ENGINE.parents[2]

CONFIG_DIR_ENV = "INTERSTITIAL_CONFIG_DIR"
DATA_DIR_ENV = "INTERSTITIAL_DATA_DIR"
CACHE_DIR_ENV = "INTERSTITIAL_CACHE_DIR"


def from_env(name: str, fallback: Path) -> Path:
    named = (os.environ.get(name) or "").strip()
    if not named:
        return fallback
    path = Path(named)
    try:  # no home in the environment: leave `~` as written, never raise here
        return path.expanduser()
    except RuntimeError:
        return path


def config_dir() -> Path:
    """The engine's settings ($INTERSTITIAL_CONFIG_DIR)."""
    return from_env(CONFIG_DIR_ENV, LOOM_ROOT / "config" / "interstitial")


def models_config() -> Path:
    """The model profiles every step chooses from."""
    return config_dir() / "web_models.yaml"


def warp_dependency() -> Path:
    """The pinned WARP release; its snapshot_root is read against this file."""
    return config_dir() / "warp_dependency.yaml"


def work_dir() -> Path:
    """Runtime state of the engine, under Loom's media folder."""
    return LOOM_ROOT / "media" / "interstitial"


def default_data_dir() -> Path:
    """Papers kept by the file store ($INTERSTITIAL_DATA_DIR)."""
    return from_env(DATA_DIR_ENV, work_dir() / "papers")


def default_cache_dir() -> Path:
    """The CAMO clone and the HTTP caches ($INTERSTITIAL_CACHE_DIR)."""
    return from_env(CACHE_DIR_ENV, work_dir() / "cache")
