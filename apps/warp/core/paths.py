"""Where WARP's configuration and snapshots live inside a Loom checkout.

The approved releases and their verified snapshots are config, not code
(CLAUDE.md, principle 2): `config/warp/`. `$WARP_CONFIG_DIR` moves it, for a
test or a deployment, without touching a tracked file.
"""

from __future__ import annotations

import os
from pathlib import Path

CORE = Path(__file__).resolve().parent
LOOM_ROOT = CORE.parents[2]

CONFIG_DIR_ENV = "WARP_CONFIG_DIR"


def config_dir() -> Path:
    """WARP's settings in Loom ($WARP_CONFIG_DIR)."""
    named = (os.environ.get(CONFIG_DIR_ENV) or "").strip()
    if not named:
        return LOOM_ROOT / "config" / "warp"
    path = Path(named)
    try:  # no home in the environment: leave `~` as written, never raise here
        return path.expanduser()
    except RuntimeError:
        return path


def registry() -> Path:
    """The approved WARP releases and the default one; its snapshot_root is
    read against this file."""
    return config_dir() / "registry.yaml"
