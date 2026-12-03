"""Fixtures for WARP's core: the pinned snapshot, offline.

Tests that need the real release skip, with the command that fixes it, when
this workstation has not acquired it.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _workstation_paths_out_of_the_way(monkeypatch):
    for name in ("WARP_CHECKOUT", "WARP_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session")
def warp_release():
    from apps.warp.core import warp_snapshot

    try:
        return warp_snapshot.load()
    except warp_snapshot.SnapshotError as exc:
        pytest.skip(
            f"WARP snapshot unavailable ({exc}); run `python manage.py warp acquire`"
        )


@pytest.fixture(scope="session")
def warp_schema(warp_release):
    from apps.warp.core import warp_adapter

    return warp_adapter.open_schema(warp_release)
