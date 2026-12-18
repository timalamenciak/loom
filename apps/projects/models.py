from django.conf import settings
from django.db import models


class Workflow(models.TextChoices):
    """How a project's documents are annotated. Set once for the whole project
    by its owner and copied to each assignment as the record of how its work
    was done."""

    MANUAL = "manual", "Manual WARP annotation"
    INTERSTITIAL = "interstitial", "Interstitial sentences"


class AnnotationPass(models.TextChoices):
    """How deep this project annotates each paper. Projects can start on Pass 1
    (EcoStudy metadata and Level 0 design facts) and later switch to Pass 2
    (full statements) when capacity is available."""

    PASS1_STUDY = "pass1_study", "Pass 1: Study metadata & design only"
    PASS2_STATEMENTS = "pass2_statements", "Pass 1 + Pass 2: Studies & statements"


def default_warp_commit():
    """The registry's default release, pinned when a project is made."""
    from apps.warp.pins import default_commit

    return default_commit()


class Project(models.Model):
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="owned_projects",
    )
    # Every assignment in the project uses this workflow. It is also the
    # interstitial workflow's switch (CLAUDE.md, principle 6): model-assisted
    # by design, so a project is manual until the owner chooses otherwise.
    # Changed only through services.set_project_workflow, which refuses once
    # work has started.
    workflow = models.CharField(
        max_length=20, choices=Workflow.choices, default=Workflow.MANUAL
    )
    # Which annotation passes this project runs. Reversible: a project that
    # started with Pass 1 (study catalogue) can enable Pass 2 (statements)
    # whenever capacity arrives without losing verified studies.
    annotation_pass = models.CharField(
        max_length=24,
        choices=AnnotationPass.choices,
        default=AnnotationPass.PASS2_STATEMENTS,
    )
    # Defaults for new interstitial papers: predicate_group, and the model
    # profile for each step (extract, annotate, judge) by name.
    interstitial_settings = models.JSONField(default=dict, blank=True)
    # The approved WARP release (config/warp/registry.yaml) the project
    # annotates against; moved only through apps.warp.pins.upgrade_pin.
    warp_commit = models.CharField(
        max_length=40, blank=True, default=default_warp_commit
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    def member_role(self, user):
        """Return this user's role string in the project, or None."""
        try:
            return self.memberships.get(user=user).role
        except ProjectMembership.DoesNotExist:
            return None


class ProjectMembership(models.Model):
    ROLE_ADMIN = "admin"
    ROLE_REVIEWER = "reviewer"
    ROLE_ANNOTATOR = "annotator"
    ROLE_CHOICES = [
        (ROLE_ADMIN, "Admin"),
        (ROLE_REVIEWER, "Reviewer"),
        (ROLE_ANNOTATOR, "Annotator"),
    ]

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="memberships"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="project_memberships",
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=ROLE_ANNOTATOR)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("project", "user")]
        ordering = ["role", "user__username"]

    def __str__(self):
        return f"{self.user.username} ({self.role}) in {self.project}"


class Document(models.Model):
    SOURCE_PDF_UPLOAD = "pdf_upload"
    SOURCE_RIS_IMPORT = "ris_import"
    SOURCE_MANUAL = "manual"
    SOURCE_CHOICES = [
        (SOURCE_PDF_UPLOAD, "PDF Upload"),
        (SOURCE_RIS_IMPORT, "RIS Import"),
        (SOURCE_MANUAL, "Manual"),
    ]

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="documents"
    )
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)

    # PDF — nullable until a file is attached
    pdf_file = models.FileField(upload_to="pdfs/", null=True, blank=True)
    sha256 = models.CharField(max_length=64, null=True, blank=True)
    # The text annotations index is a DocumentText (apps/documents/text.py).

    # Bibliographic fields
    title = models.TextField()
    authors = models.JSONField(default=list)
    year = models.IntegerField(null=True, blank=True)
    doi = models.CharField(max_length=512, null=True, blank=True, db_index=True)
    pmid = models.CharField(max_length=64, blank=True)
    journal = models.CharField(max_length=512, blank=True)
    abstract = models.TextField(blank=True)
    ris_raw = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "doi"],
                condition=models.Q(doi__isnull=False) & ~models.Q(doi=""),
                name="unique_document_doi_per_project",
            )
        ]

    def __str__(self):
        return self.title[:80]

    @property
    def has_pdf(self):
        return bool(self.pdf_file)

    @property
    def text_source(self):
        if self.pdf_file:
            return "pdf"
        if self.abstract:
            return "abstract"
        return "none"

    @property
    def short_authors(self):
        if not self.authors:
            return ""
        if len(self.authors) == 1:
            return self.authors[0]
        if len(self.authors) == 2:
            return f"{self.authors[0]} & {self.authors[1]}"
        return f"{self.authors[0]} et al."


class Assignment(models.Model):
    STATUS_ASSIGNED = "assigned"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_SUBMITTED = "submitted"
    STATUS_REVIEWED = "reviewed"
    STATUS_RETURNED = "returned"
    STATUS_CHOICES = [
        (STATUS_ASSIGNED, "Assigned"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_REVIEWED, "Reviewed"),
        (STATUS_RETURNED, "Returned"),
    ]
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="assignments"
    )
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="assignments"
    )
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="assignments",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="assignments_given",
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_ASSIGNED
    )
    has_validation_issues = models.BooleanField(default=False)
    validation_issues = models.JSONField(default=list, blank=True)
    # Copied from the project when assigned: the record of how this work is
    # done. Each workflow's views refuse the other's.
    workflow = models.CharField(
        max_length=20, choices=Workflow.choices, default=Workflow.MANUAL
    )
    # Per-pass completion state tracked in Loom (never via WARP review_flags,
    # which cause quantitative exporters to drop records).
    pass_status = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("document", "annotator")]
        ordering = ["-assigned_at"]

    def __str__(self):
        return f"{self.annotator.username} → {self.document.title[:50]} [{self.status}]"


class WorkSession(models.Model):
    """Active-time tracking for a single annotation sitting."""

    SOURCE_AUTO = "auto"
    SOURCE_MANUAL = "manual"
    SOURCE_CHOICES = [
        (SOURCE_AUTO, "Auto"),
        (SOURCE_MANUAL, "Manual"),
    ]

    assignment = models.ForeignKey(
        "projects.Assignment",
        on_delete=models.CASCADE,
        related_name="sessions",
    )
    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="work_sessions",
    )
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    active_seconds = models.PositiveIntegerField(default=0)
    idle_seconds = models.PositiveIntegerField(default=0)
    open_seconds = models.PositiveIntegerField(default=0)
    source = models.CharField(
        max_length=10, choices=SOURCE_CHOICES, default=SOURCE_AUTO
    )

    class Meta:
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["assignment", "annotator"],
                condition=models.Q(ended_at__isnull=True),
                name="projects_one_open_session",
            )
        ]

    def __str__(self):
        mins = self.active_seconds // 60
        return f"Session by {self.annotator.username} ({mins}m active)"
