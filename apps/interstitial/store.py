"""The engine's paper store, kept in Postgres (`paper_store.PaperStore`).

Review state lives in `InterstitialPaper.state` (JSONB); the paper's working
files live under `MEDIA_ROOT/interstitial/papers/<identifier>/`.

The lock. The engine runs every read-modify-save inside `store.lock`, and its
jobs save from the worker process while people save from the web processes,
so the lock must hold across processes. On Postgres it is a session-level
advisory lock (re-entrant within a session, which is one thread's connection
in Django) taken under an in-process re-entrant lock; elsewhere (SQLite in
tests, one process) the in-process lock alone. It guards short read-and-save
sections only: the engine never holds it while a model call runs.
"""

from __future__ import annotations

import copy
import threading
import uuid
from pathlib import Path

from django.conf import settings
from django.db import connection

from apps.interstitial.engine import review_state
from apps.interstitial.engine.paper_store import (
    IDENTIFIER,
    INTERRUPTED,
    SUMMARY_FIELDS,
    PaperNotFound,
    prepare_for_save,
)

from .models import InterstitialPaper

# One application-wide advisory lock key: "loom.interstitial" as a bigint.
ADVISORY_KEY = int.from_bytes(b"loomint", "big")


def papers_root() -> Path:
    return Path(settings.MEDIA_ROOT) / "interstitial" / "papers"


class DatabaseLock:
    """Re-entrant within a thread, exclusive across threads and processes."""

    def __init__(self):
        self._local = threading.RLock()
        self._depth = threading.local()

    def __enter__(self):
        self._local.acquire()
        depth = getattr(self._depth, "value", 0)
        if depth == 0 and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(%s)", [ADVISORY_KEY])
        self._depth.value = depth + 1
        return self

    def __exit__(self, *exc):
        self._depth.value -= 1
        try:
            if self._depth.value == 0 and connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(%s)", [ADVISORY_KEY])
        finally:
            self._local.release()
        return False


def warp_commit(state: dict) -> str:
    dependency = (state.get("schema") or {}).get("dependency") or {}
    return str(dependency.get("commit") or "")[:40]


class DatabaseStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else papers_root()
        self.lock = DatabaseLock()

    def new_identifier(self):
        return uuid.uuid4().hex

    def directory(self, identifier):
        if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
            raise PaperNotFound(identifier)
        return self.root / identifier

    def create(self, identifier):
        directory = self.directory(identifier)
        directory.mkdir(parents=True)
        return directory

    def read(self, identifier):
        self.directory(identifier)  # refuses an id that cannot be a paper
        state = (
            InterstitialPaper.objects.filter(identifier=identifier)
            .values_list("state", flat=True)
            .first()
        )
        if not state:
            raise PaperNotFound(identifier)
        return review_state.upgrade(copy.deepcopy(state))

    def save(self, state):
        prepare_for_save(state)
        InterstitialPaper.objects.update_or_create(
            identifier=state["id"],
            defaults={
                "state": state,
                "busy": bool(state.get("busy")),
                "predicate_group": state.get("predicate_group") or "",
                "warp_commit": warp_commit(state),
            },
        )

    def summaries(self):
        rows = InterstitialPaper.objects.values_list("state", flat=True)
        values = [state for state in rows if state]
        return [
            {key: state.get(key) for key in SUMMARY_FIELDS}
            for state in sorted(values, key=lambda s: s["updated"], reverse=True)
        ]

    def recover_interrupted(self, keep=()):
        """Mark papers left busy by a stopped worker, except those in `keep`
        (papers whose jobs are still queued: Loom's queue survives a restart).
        Only the worker calls this, at start: a web process restarting must
        not interrupt a job."""
        with self.lock:
            for paper in InterstitialPaper.objects.filter(busy=True).exclude(
                identifier__in=list(keep)
            ):
                state = dict(paper.state)
                state.update(INTERRUPTED)
                self.save(state)
