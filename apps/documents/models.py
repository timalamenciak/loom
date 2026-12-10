from django.conf import settings
from django.db import models


class DocumentText(models.Model):
    """A document's canonical text: one docling conversion per heading mode.

    Every offset either workflow records (a manual span, an interstitial
    passage) indexes the characters of one of these, so two annotators of one
    paper point at the same text. The row is also the conversion's queue
    entry: the job worker (`process_jobs`) converts pending rows. A document
    without a PDF has an `abstract` text, made at once from its abstract.
    """

    ABSTRACT = "abstract"
    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_DONE = "done"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_DONE, "Done"),
        (STATUS_FAILED, "Failed"),
    ]

    document = models.ForeignKey(
        "projects.Document", on_delete=models.CASCADE, related_name="texts"
    )
    # A docling heading mode (pipeline.CONVERSIONS) or "abstract".
    conversion = models.CharField(max_length=20)
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True
    )
    canonical_text = models.TextField(blank=True)
    markdown = models.TextField(blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    extractor_version = models.CharField(max_length=100, blank=True)
    error = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="requested_texts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "conversion"],
                name="documents_one_text_per_conversion",
            )
        ]

    def __str__(self):
        return f"{self.document_id} {self.conversion} [{self.status}]"

    @property
    def ready(self):
        return self.status == self.STATUS_DONE


class TextSpan(models.Model):
    document = models.ForeignKey(
        "projects.Document",
        on_delete=models.CASCADE,
        related_name="spans",
    )
    # The text the offsets index; empty only for a free-text excerpt, which
    # has no position in the document. RESTRICT, as for AnnotationSet: a
    # document or project delete cascades through.
    document_text = models.ForeignKey(
        DocumentText,
        null=True,
        blank=True,
        on_delete=models.RESTRICT,
        related_name="spans",
    )
    start_char = models.IntegerField()
    end_char = models.IntegerField()
    text = models.TextField(blank=True)
    text_source = models.CharField(max_length=20, default="canonical_text")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="created_spans",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start_char", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(start_char__gte=0),
                name="documents_span_start_nonnegative",
            ),
            models.CheckConstraint(
                condition=models.Q(end_char__gt=models.F("start_char")),
                name="documents_span_end_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["document", "start_char", "end_char"],
                name="documents_t_documen_7414e6_idx",
            ),
        ]

    def __str__(self):
        return f"[{self.start_char}:{self.end_char}] {self.text[:40]!r}"
