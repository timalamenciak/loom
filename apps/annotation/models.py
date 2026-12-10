"""The manual WARP workflow's storage: one AnnotationSet per manual assignment.

WARP's content lives in JSONB `record`s, exactly as the form bound it
(authorable slots, references as handles); only what Loom queries or indexes
is a column (handles, group, predicate, status, who and when). Records are
turned into a WARP fragment (fragments.py) and checked, assembled and
exported through apps/warp/core, so a new predicate group needs no model
change. Every write goes through services.py, which audits it.
"""

from django.conf import settings
from django.db import models


class AnnotationSet(models.Model):
    """One annotator's annotation of one document, under one WARP release."""

    assignment = models.OneToOneField(
        "projects.Assignment", on_delete=models.CASCADE, related_name="annotation_set"
    )
    # The text every span of this set indexes. RESTRICT, not PROTECT: the
    # text can't be deleted out from under the set, but deleting the project
    # or document (which cascades to both) still works.
    document_text = models.ForeignKey(
        "documents.DocumentText", on_delete=models.RESTRICT, related_name="+"
    )
    # The WARP release the records were bound against; moves with the project.
    warp_commit = models.CharField(max_length=40)
    # Terms the annotator chose from a lookup, as grounding records them:
    # [{id, label, source, target}]; a term slot may hold only these, a
    # registered local term or a TODO: placeholder.
    selected_terms = models.JSONField(default=list, blank=True)
    # The last handle number given out (node:h<n>, @s<n>, @r<n>).
    last_handle = models.PositiveIntegerField(default=0)
    # WARP's own checks over the whole set (assembled, derived, its scripts
    # run, rendered), done by the worker: checking.py.
    CHECK_PENDING, CHECK_RUNNING = "pending", "running"
    CHECK_DONE, CHECK_FAILED = "done", "failed"
    CHECK_CHOICES = [
        (CHECK_PENDING, "Pending"),
        (CHECK_RUNNING, "Running"),
        (CHECK_DONE, "Done"),
        (CHECK_FAILED, "Failed"),
    ]
    check_status = models.CharField(
        max_length=10, choices=CHECK_CHOICES, blank=True, db_index=True
    )
    check_result = models.JSONField(null=True, blank=True)
    check_requested_at = models.DateTimeField(null=True, blank=True)
    check_finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Annotation set for assignment {self.assignment_id}"


class Node(models.Model):
    """A CausalNode, with its definition when made from a node template."""

    annotation_set = models.ForeignKey(
        AnnotationSet, on_delete=models.CASCADE, related_name="nodes"
    )
    handle = models.CharField(max_length=40)  # node:h<n>
    name = models.CharField(max_length=500)
    template = models.CharField(max_length=200, blank=True)
    record = models.JSONField(default=dict)  # CausalNode's authorable slots
    # NodeDefinition's authorable slots ({template, fillers: [{var, value}]}).
    definition = models.JSONField(null=True, blank=True)
    spans = models.ManyToManyField(
        "documents.TextSpan", blank=True, related_name="warp_nodes"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # Not annotation_node: that was the CAMO node table, which
        # projects.0002 drops by name on an upgrade.
        db_table = "annotation_warp_node"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["annotation_set", "handle"], name="annotation_node_handle"
            )
        ]

    def __str__(self):
        return f"{self.handle} {self.name}"


class SupportingRecord(models.Model):
    """A record in one of StatementSet's supporting collections (a criteria
    set, a study result, an agent the source names, a site definition ...)."""

    annotation_set = models.ForeignKey(
        AnnotationSet, on_delete=models.CASCADE, related_name="records"
    )
    collection = models.CharField(max_length=60)  # the StatementSet slot
    handle = models.CharField(max_length=40)  # @r<n>, or a node handle
    label = models.CharField(max_length=500, blank=True)
    record = models.JSONField(default=dict)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["collection", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["annotation_set", "collection", "handle"],
                name="annotation_record_handle",
            )
        ]

    def __str__(self):
        return f"{self.collection} {self.handle} {self.label}"


class Statement(models.Model):
    """One statement of a predicate group, from the text its spans mark."""

    STATUS_DRAFT = "draft"
    STATUS_COMPLETE = "complete"
    STATUS_REVIEWED = "reviewed"
    STATUS_GOLD = "gold"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Draft"),
        (STATUS_COMPLETE, "Complete"),
        (STATUS_REVIEWED, "Reviewed"),
        (STATUS_GOLD, "Gold"),
    ]

    annotation_set = models.ForeignKey(
        AnnotationSet, on_delete=models.CASCADE, related_name="statements"
    )
    handle = models.CharField(max_length=40)  # @s<n>
    group = models.CharField(max_length=60, db_index=True)
    predicate = models.CharField(max_length=200, blank=True)
    status = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT, db_index=True
    )
    record = models.JSONField(default=dict)  # the statement class's form, bound
    spans = models.ManyToManyField(
        "documents.TextSpan", blank=True, related_name="warp_statements"
    )
    # The last check: {fragment_hash, warp_commit, valid, problems, ...}.
    validation = models.JSONField(null=True, blank=True)
    # WARP's rendering of it, from the last whole-set check: {fragment_hash, text}.
    rendering = models.JSONField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    adjudicated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    adjudicated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["annotation_set", "handle"], name="annotation_statement_handle"
            )
        ]

    def __str__(self):
        return f"{self.handle} {self.group} [{self.status}]"
