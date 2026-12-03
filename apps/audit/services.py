"""Writing to the append-only audit log.

Every app records its changes through `emit`, so the log has one shape no
matter which workflow wrote it.
"""

from .models import AuditEvent


def emit(actor, action: str, target_type: str, target_id="", diff: dict | None = None):
    """Append one AuditEvent and return it."""
    return AuditEvent.objects.create(
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        diff=diff or {},
    )
