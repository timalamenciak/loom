"""The job queues the worker (`manage.py process_jobs`) runs.

Each app registers its queue in its AppConfig.ready: how to recover what a
stopped worker left running, how to claim the next item, and how to run it
(never raising). The worker takes the queues in turn, one item at a time,
so a long document conversion and a model call share it fairly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class Queue:
    name: str
    recover: Callable[[], int]
    claim: Callable[[], Any]
    run: Callable[[Any], Any]
    describe: Callable[[Any], str] = str


QUEUES: dict[str, Queue] = {}


def register(queue: Queue) -> None:
    QUEUES[queue.name] = queue


def recover() -> dict[str, int]:
    return {name: queue.recover() for name, queue in QUEUES.items()}


def run_next(after: str | None = None) -> tuple[str, Any] | None:
    """Claim and run one item, starting with the queue after `after`.
    Returns (queue name, the item as run) or None when every queue is empty."""
    names = list(QUEUES)
    if after in names:
        start = names.index(after) + 1
        names = names[start:] + names[:start]
    for name in names:
        queue = QUEUES[name]
        item = queue.claim()
        if item is not None:
            return name, queue.run(item)
    return None
