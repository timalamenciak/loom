"""Authorization policy for annotator-owned graph and span operations.

Views should use these helpers instead of treating project membership as write
authorization.  Reviewers and project administrators have their own review
surface; they may annotate a document only when they also have an assignment.
"""

from django.core.exceptions import PermissionDenied

from apps.projects.models import Assignment, ProjectMembership, Workflow

EDITABLE_ASSIGNMENT_STATUSES = frozenset(
    {
        Assignment.STATUS_ASSIGNED,
        Assignment.STATUS_IN_PROGRESS,
        Assignment.STATUS_RETURNED,
    }
)


def require_annotation_assignment(
    document, user, workflow=Workflow.GRAPH
) -> Assignment:
    """Return the user's assignment for *document* or deny access.

    An assignment belongs to one workflow; each workflow's views pass their
    own, so graph views refuse interstitial assignments and the reverse.
    """
    if not ProjectMembership.objects.filter(
        project=document.project,
        user=user,
    ).exists():
        raise PermissionDenied("You are not a member of this project.")
    try:
        assignment = Assignment.objects.select_related("graph__schema_version").get(
            document=document,
            project=document.project,
            annotator=user,
        )
    except Assignment.DoesNotExist as exc:
        raise PermissionDenied(
            "This document is not assigned to you for annotation."
        ) from exc
    if assignment.workflow != workflow:
        raise PermissionDenied(
            "This document is assigned to you for "
            f"{assignment.get_workflow_display().lower()}, not "
            f"{Workflow(workflow).label.lower()}."
        )
    return assignment


def assignment_is_editable(assignment: Assignment) -> bool:
    """Return whether an annotator may mutate this assignment's graph."""
    return assignment.status in EDITABLE_ASSIGNMENT_STATUSES


def require_editable_assignment(document, user) -> Assignment:
    """Return an editable assignment or deny graph/span mutation."""
    assignment = require_annotation_assignment(document, user)
    if not assignment_is_editable(assignment):
        raise PermissionDenied(
            "Submitted or reviewed annotations are read-only unless returned."
        )
    return assignment


def require_import_access(document, user) -> tuple[Assignment | None, bool]:
    """Authorize a bulk graph import (Excel/YAML). Return (assignment, is_admin).

    Admins/superusers bypass Assignment status entirely — they may import
    into reviewed/gold edges. Everyone else must hold an editable
    Assignment for this document, identical to the rule manual node/edge
    edits already enforce via require_editable_assignment().
    """
    membership = ProjectMembership.objects.filter(
        project=document.project, user=user
    ).first()
    is_admin = user.is_superuser or (
        membership is not None and membership.role == ProjectMembership.ROLE_ADMIN
    )
    if is_admin:
        return None, True
    return require_editable_assignment(document, user), False
