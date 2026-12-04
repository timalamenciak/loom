"""Timed work sessions: active time-on-task per assignment.

Shared by every workflow. A session accrues only while the page is visible and
the annotator is active (the client heartbeat sends active and idle deltas);
`open_seconds` is wall-clock time, recorded on close and never reported as
labour.
"""

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.audit.services import emit

from .models import WorkSession


@transaction.atomic
def open_session(assignment, annotator) -> WorkSession:
    """Return the current open WorkSession, creating one if needed."""
    if assignment.annotator_id != annotator.pk:
        raise ValueError("WorkSession annotator must own the assignment.")
    assignment = type(assignment).objects.select_for_update().get(pk=assignment.pk)
    session = WorkSession.objects.filter(
        assignment=assignment,
        annotator=annotator,
        ended_at__isnull=True,
    ).first()
    if session is None:
        session = WorkSession.objects.create(assignment=assignment, annotator=annotator)
        emit(annotator, "session.open", "WorkSession", session.pk)
    return session


def heartbeat(session, active_delta: int, idle_delta: int) -> None:
    """Accumulate time deltas sent by the client heartbeat."""
    WorkSession.objects.filter(pk=session.pk, ended_at__isnull=True).update(
        active_seconds=F("active_seconds") + max(0, active_delta),
        idle_seconds=F("idle_seconds") + max(0, idle_delta),
    )
    session.refresh_from_db()


@transaction.atomic
def close_session(session) -> None:
    """Mark a session ended and record wall-clock open_seconds."""
    session.refresh_from_db()
    if session.ended_at is not None:
        return
    now = timezone.now()
    open_sec = int((now - session.started_at).total_seconds())
    WorkSession.objects.filter(pk=session.pk).update(
        ended_at=now,
        open_seconds=open_sec,
    )
    session.refresh_from_db()
    emit(
        session.annotator,
        "session.close",
        "WorkSession",
        session.pk,
        {
            "active_seconds": session.active_seconds,
            "open_seconds": session.open_seconds,
        },
    )
