"""The manual WARP annotation workflow, being rebuilt.

The CAMO graph editor was removed with CAMO. Until the WARP editor lands,
manual assignments open this page, so links from the project pages keep
working and nobody meets an error.
"""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render
from django.views import View

from apps.projects.models import Document, Project, ProjectMembership
from apps.projects.policies import require_annotation_assignment


class ManualWorkflowPlaceholderView(LoginRequiredMixin, View):
    """Annotators reach it through their manual assignment; reviewers and
    admins through the document's review link."""

    reviewing = False

    def get(self, request, pk, doc_pk):
        project = get_object_or_404(Project, pk=pk)
        document = get_object_or_404(Document, pk=doc_pk, project=project)
        if self.reviewing:
            role = project.member_role(request.user)
            if not (
                request.user.is_superuser
                or role
                in (ProjectMembership.ROLE_ADMIN, ProjectMembership.ROLE_REVIEWER)
            ):
                raise PermissionDenied
        else:
            require_annotation_assignment(document, request.user)
        return render(
            request,
            "annotation/being_rebuilt.html",
            {"project": project, "document": document},
        )
