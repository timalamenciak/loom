"""Where a paper's review state and its working files live.

A paper is two things: its review state (one JSON-shaped dict, the format
`review_state.py` documents) and a working directory of files the pipeline
reads and writes beside it (the PDF, the converted text, the corpus, the
terminology and Crossref caches). `review_service.ReviewService` only ever
reaches either through a `PaperStore`, so a host other than the local Flask
server (Loom, which keeps the state in Postgres) supplies its own store and
leaves the pipeline alone.

What a store must provide:

| member | contract |
|---|---|
| `lock` | a re-entrant context manager. Every read-modify-save in the service runs inside it, and so does every job's save, so it must exclude every other process that writes the same papers. A thread lock is enough for one server process; a host with several processes needs a cross-process lock. |
| `new_identifier()` | a fresh paper id: 32 lowercase hex characters |
| `create(identifier)` | make the paper's working directory, which must not exist yet, and return it |
| `directory(identifier)` | the paper's working directory, as a `Path`; raises `PaperNotFound` for an id that cannot be one |
| `read(identifier)` | the saved state, through `review_state.upgrade`; raises `PaperNotFound` |
| `save(state)` | stamp `updated`, strip computed freshness, and persist |
| `summaries()` | every paper's `id, filename, updated, busy, message`, newest first |
| `recover_interrupted()` | mark every paper saved as `busy` as interrupted (a restart) |

`FileStore` is the store the local server has always used: one directory per
paper under a root, with `state.json` inside it.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from apps.interstitial.engine import review_state

IDENTIFIER = re.compile(r"[0-9a-f]{32}")
SUMMARY_FIELDS = ("id", "filename", "updated", "busy", "message")
INTERRUPTED = dict(busy=False, message="Interrupted by a restart. Retry the unfinished step.",
                   error="The previous job was interrupted.")


class PaperNotFound(LookupError):
    """No paper has this identifier, or the identifier cannot be one."""


def now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def prepare_for_save(state):
    """What every store does to a state before persisting it."""
    state["updated"] = now()
    for finding in state.get("findings") or []:
        review_state.strip_freshness(finding)
    return state


class PaperStore(Protocol):
    lock: object

    def new_identifier(self) -> str: ...
    def create(self, identifier: str) -> Path: ...
    def directory(self, identifier: str) -> Path: ...
    def read(self, identifier: str) -> dict: ...
    def save(self, state: dict) -> None: ...
    def summaries(self) -> list[dict]: ...
    def recover_interrupted(self) -> None: ...


class FileStore:
    """One directory per paper under `root`, holding `state.json`."""

    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self.recover_interrupted()

    def recover_interrupted(self):
        with self.lock:
            for path in self.root.glob("*/state.json"):
                state = json.loads(path.read_text(encoding="utf-8"))
                if state.get("busy"):
                    state.update(INTERRUPTED)
                    write_json(path, state)

    def new_identifier(self):
        return uuid.uuid4().hex

    def directory(self, identifier):
        if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
            raise PaperNotFound(identifier)
        return self.root / identifier

    def create(self, identifier):
        directory = self.directory(identifier)
        directory.mkdir()
        return directory

    def read(self, identifier):
        path = self.directory(identifier) / "state.json"
        if not path.is_file():
            raise PaperNotFound(identifier)
        # Format-2 papers get their defaults filled (idempotent); a legacy CAMO
        # paper comes back exactly as it was saved and is never migrated here.
        return review_state.upgrade(json.loads(path.read_text(encoding="utf-8")))

    def save(self, state):
        prepare_for_save(state)
        write_json(self.directory(state["id"]) / "state.json", state)

    def summaries(self):
        with self.lock:
            values = [json.loads(p.read_text(encoding="utf-8"))
                      for p in self.root.glob("*/state.json")]
        return [{k: s[k] for k in SUMMARY_FIELDS}
                for s in sorted(values, key=lambda s: s["updated"], reverse=True)]
