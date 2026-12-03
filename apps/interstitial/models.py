from django.conf import settings
from django.db import models


class InterstitialPaper(models.Model):
    """One assignment's paper in the interstitial workflow.

    `state` is the engine's review state, exactly as `review_state.py`
    documents it (findings, sentences, annotations, revisions, corpus), stored
    as JSONB and written only through `store.DatabaseStore`. Only what Loom
    queries is promoted to columns. The paper's working files (the PDF copy,
    the converted text, caches) live in `MEDIA_ROOT/interstitial/papers/<id>/`.
    """

    # The engine's paper id: 32 lowercase hex characters.
    identifier = models.CharField(max_length=32, unique=True)
    # Null only between the engine creating the paper and Loom linking it, which
    # happens in one transaction (services.open_paper).
    assignment = models.OneToOneField(
        "projects.Assignment",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="interstitial_paper",
    )
    state = models.JSONField(default=dict)
    predicate_group = models.CharField(max_length=50, blank=True)
    busy = models.BooleanField(default=False)
    # The pinned WARP release the paper was created against (reproducibility).
    warp_commit = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"Interstitial paper {self.identifier[:8]} ({self.assignment_id})"


class InterstitialJob(models.Model):
    """A queued step of the workflow, run by `process_interstitial_jobs`.

    The engine marks the paper busy when it queues a step; the worker runs
    `ReviewService.work`, which saves success or failure on the paper itself.
    This row is the queue and the record of what ran, for whom, and when.
    """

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

    paper = models.ForeignKey(
        InterstitialPaper, on_delete=models.CASCADE, related_name="jobs"
    )
    step = models.CharField(max_length=20)
    # The model profile the step runs with (a copy, as the engine passes it).
    profile = models.JSONField(null=True, blank=True)
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="interstitial_jobs",
    )
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.step} for {self.paper.identifier[:8]} [{self.status}]"
