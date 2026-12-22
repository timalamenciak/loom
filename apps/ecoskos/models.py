"""Imported ecoskos releases and their concepts.

ecoskos (EcoWeaver's SKOS vocabulary of prototype terms) is minted in its own
repository; Loom only imports its releases (`import_ecoskos`, through
`services.import_release`). Concepts are keyed by IRI and never deleted: a
concept missing from a newer release is an import error. Each concept row
holds the fields of the latest release it was seen in; the audit log records
what each import changed.
"""

from django.conf import settings
from django.db import models


class VocabRelease(models.Model):
    """One imported ecoskos release (`loom.json`), exactly as it was read."""

    version = models.CharField(max_length=32, unique=True)
    scheme = models.CharField(max_length=500)
    generated = models.DateTimeField()
    # The path or URL it was imported from, and the SHA-256 of its bytes.
    source = models.CharField(max_length=1000)
    sha256 = models.CharField(max_length=64)
    concept_count = models.PositiveIntegerField()
    imported_at = models.DateTimeField(auto_now_add=True)
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # The release Loom grounds against, unless settings.ECOSKOS_VERSION pins
    # another (services.active_release).
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["-imported_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["is_active"],
                condition=models.Q(is_active=True),
                name="ecoskos_one_active_release",
            )
        ]

    def __str__(self):
        return f"ecoskos {self.version}"


class PrototypeConcept(models.Model):
    """An ecoskos concept, with every field of `loom.json`."""

    STATUS_CHOICES = [
        ("proposed", "Proposed"),
        ("submitted", "Submitted"),
        ("accepted", "Accepted"),
        ("deprecated", "Deprecated"),
        ("rejected", "Rejected"),
    ]

    iri = models.CharField(max_length=200, unique=True)
    curie = models.CharField(max_length=40, unique=True)
    label = models.CharField(max_length=500)
    alt_labels = models.JSONField(default=list, blank=True)
    definition = models.TextField()
    scope_note = models.TextField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, db_index=True)
    deprecated = models.BooleanField(default=False)
    # An upstream IRI (accepted) or another ecoskos IRI (deprecated); the end
    # of the chain is contract.resolve's job.
    replaced_by = models.CharField(max_length=500, null=True, blank=True)
    broader = models.JSONField(default=list, blank=True)
    exact_match = models.JSONField(default=list, blank=True)
    close_match = models.JSONField(default=list, blank=True)
    broad_match = models.JSONField(default=list, blank=True)
    target_ontology = models.CharField(
        max_length=100, null=True, blank=True, db_index=True
    )
    linked_issues = models.JSONField(default=list, blank=True)
    created = models.DateField()
    modified = models.DateField(null=True, blank=True)
    source = models.TextField(null=True, blank=True)
    first_seen_in = models.ForeignKey(
        VocabRelease, on_delete=models.PROTECT, related_name="+"
    )
    last_seen_in = models.ForeignKey(
        VocabRelease, on_delete=models.PROTECT, related_name="concepts"
    )

    class Meta:
        ordering = ["curie"]

    def __str__(self):
        return f"{self.curie} {self.label}"


class GapFlag(models.Model):
    """A phrase that could not be grounded for one slot: flagged by an
    annotator, by the model's grounding step, or converted from a value
    stored before flags existed. The slot holds `TODO:gap-<key>`, which WARP
    accepts as a placeholder, until someone resolves it. Curators decide what
    a flag becomes; Loom never mints a term for it.

    Anchored to the most specific slot: a node template's variable
    (`template:<id>.<var>` on a node) or a statement slot (`<Class>.<slot>`),
    with the phrase, its characters in the sentence it came from, and a
    snapshot of that sentence (the interstitial sentence, or in the manual
    workflow the text the node or statement was made from).
    """

    ORIGIN_CHOICES = [
        ("annotator", "Annotator"),
        ("model", "Model"),
        ("legacy", "Legacy value"),
        ("rejected_term", "Rejected prototype term"),
    ]
    STATUS_OPEN = "open"
    STATUS_RESOLVED = "resolved"
    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_RESOLVED, "Resolved"),
        ("decomposed", "Decomposed"),
        ("kept_as_text", "Kept as text"),
        ("requested", "Requested"),
        ("minted", "Minted"),
    ]
    WORKFLOW_CHOICES = [("manual", "Manual"), ("interstitial", "Interstitial")]

    # The slot holds TODO:gap-<key>.
    key = models.CharField(max_length=32, unique=True)
    project = models.ForeignKey(
        "projects.Project", on_delete=models.CASCADE, related_name="+"
    )
    document = models.ForeignKey(
        "projects.Document", on_delete=models.CASCADE, related_name="+"
    )
    assignment = models.ForeignKey(
        "projects.Assignment",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    workflow = models.CharField(max_length=12, choices=WORKFLOW_CHOICES)
    # Manual workflow: the node or statement whose slot it is (linked when the
    # form is saved; empty while the form that flagged it is still open).
    node = models.ForeignKey(
        "annotation.Node",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    statement = models.ForeignKey(
        "annotation.Statement",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # Interstitial workflow: the paper, the sentence and the handles in its
    # annotation.
    paper = models.ForeignKey(
        "interstitial.InterstitialPaper",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    finding_id = models.CharField(max_length=40, blank=True)
    statement_handle = models.CharField(max_length=60, blank=True)
    node_handle = models.CharField(max_length=60, blank=True)
    # The slot: `template:<id>.<var>` or `<Class>.<slot>`, and what it takes
    # (warp_identifiers.Target.as_dict: class or individual, prefixes).
    slot_path = models.CharField(max_length=300)
    slot_type = models.JSONField(default=dict, blank=True)
    phrase = models.TextField()
    phrase_start = models.PositiveIntegerField(null=True, blank=True)
    phrase_end = models.PositiveIntegerField(null=True, blank=True)
    sentence = models.TextField(blank=True)
    # Where the sentence came from: the quotation and passages of an
    # interstitial sentence, or the spans of a manual node or statement.
    source_span = models.JSONField(default=dict, blank=True)
    origin = models.CharField(max_length=16, choices=ORIGIN_CHOICES)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # An annotator who flagged a slot the model had already flagged.
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    note = models.TextField(blank=True)
    # What was searched for, and the best results seen (with the model's
    # scores where the model flagged it): near misses for a curator.
    searches = models.JSONField(default=list, blank=True)
    candidates = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True
    )
    # The value the slot held before (legacy), and what resolved it.
    original_value = models.TextField(blank=True)
    resolved_value = models.CharField(max_length=500, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    # The ecoskos release that was active when it was flagged.
    ecoskos_version = models.CharField(max_length=32, blank=True)
    # The curators' batch it is reviewed in (clusters.py).
    cluster = models.ForeignKey(
        "GapCluster",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="flags",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["project", "status"])]

    def __str__(self):
        return f"{self.phrase} ({self.slot_path}) [{self.status}]"

    @property
    def placeholder(self) -> str:
        return "TODO:gap-" + self.key


class GapCluster(models.Model):
    """Open flags of one slot type whose phrases normalize alike, reviewed
    together. Made by clusters.recluster; a curator may merge and split them,
    which makes the cluster `manual` (reclustering leaves it alone)."""

    STATUS_CHOICES = [
        ("open", "Open"),
        ("mapped", "Mapped to a term"),
        ("decomposed", "Decomposed"),
        ("kept_as_text", "Kept as text"),
        ("requested", "Term requested"),
        ("minted", "Term minted"),
        ("merged", "Merged into another"),
    ]

    project = models.ForeignKey(
        "projects.Project", on_delete=models.CASCADE, related_name="+"
    )
    # What the slots take ("class:PATO|OBA"), and the normalized phrase.
    slot_kind = models.CharField(max_length=300)
    phrase_key = models.CharField(max_length=500)
    status = models.CharField(max_length=14, choices=STATUS_CHOICES, default="open")
    manual = models.BooleanField(default=False)
    priority = models.BooleanField(default=False)
    # None: the threshold decides; True or False: a curator decided.
    ready_override = models.BooleanField(null=True, blank=True)
    merged_into = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-priority", "phrase_key"]
        indexes = [models.Index(fields=["project", "status"])]

    def __str__(self):
        return f"{self.phrase_key} ({self.slot_kind}) [{self.status}]"


class ClusterAction(models.Model):
    """One curator action on a cluster, with every slot it changed (before and
    after) so that it can be undone (curation.revert)."""

    ACTION_CHOICES = [
        ("map", "Map to a term"),
        ("decompose", "Decompose"),
        ("keep_as_text", "Keep as text"),
        ("request", "Request a term"),
        ("mint", "Grounded with the minted term"),
        ("merge", "Merge"),
        ("split", "Split"),
    ]

    cluster = models.ForeignKey(
        GapCluster, on_delete=models.CASCADE, related_name="actions"
    )
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(auto_now_add=True)
    # What was decided (the term, the definition, the note, the request).
    decision = models.JSONField(default=dict, blank=True)
    # [{flag, owner, before, after, status_before}] — see curation.py.
    changes = models.JSONField(default=list, blank=True)
    cluster_status_before = models.CharField(max_length=14)
    reverted_at = models.DateTimeField(null=True, blank=True)
    reverted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["-at"]


class TermRequest(models.Model):
    """A curator's request for a new ecoskos term. Loom never mints: the term
    is made in the ecoskos repository, from the issue this opens."""

    cluster = models.OneToOneField(
        GapCluster, on_delete=models.CASCADE, related_name="request"
    )
    label = models.CharField(max_length=300)
    definition = models.TextField()
    nearest_upstream = models.CharField(max_length=500, blank=True)
    target_ontology = models.CharField(max_length=100, blank=True)
    synonyms = models.JSONField(default=list, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    # Filled when the issue is opened (or its URL is recorded by hand).
    issue_url = models.URLField(max_length=500, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    # What was sent, exactly.
    payload = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"{self.label} ({self.issue_url or 'not sent'})"


class ReplacementRun(models.Model):
    """A logged rewrite of the prototype terms in a project's slots, undone
    by sync.revert. `replacements` (sync.apply_replacements): terms a release
    accepted or retired, replaced by the end of their chains; rejected ones
    became gap flags. `curies` (sync.rewrite_curies): placeholders written as
    the `ecoskos:` CURIEs of the same terms. Each change keeps the slot
    before and after, the original IRI and the release it was chosen from."""

    KIND_CHOICES = [
        ("replacements", "Release replacements"),
        ("curies", "Placeholders written as ecoskos: CURIEs"),
    ]

    kind = models.CharField(max_length=16, choices=KIND_CHOICES, default="replacements")
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    release_version = models.CharField(max_length=32)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(auto_now_add=True)
    changes = models.JSONField(default=list, blank=True)
    reverted_at = models.DateTimeField(null=True, blank=True)
    reverted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["-at"]


class SynonymRecord(models.Model):
    """A paper-specific phrase mapped by a reviewer as an added synonym
    (`skos:altLabel`) for an existing ecoskos or upstream ontology term.

    Emitted in the Stage 5 ecoskos-compliant SKOS export so curators can
    upstream synonym additions alongside new candidate terms.
    """

    project = models.ForeignKey(
        "projects.Project", on_delete=models.CASCADE, related_name="+"
    )
    document = models.ForeignKey(
        "projects.Document", on_delete=models.CASCADE, related_name="+"
    )
    paper = models.ForeignKey(
        "interstitial.InterstitialPaper",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="synonym_records",
    )
    finding_id = models.CharField(max_length=40, blank=True)
    node_handle = models.CharField(max_length=120, blank=True)
    slot_path = models.CharField(max_length=300, blank=True)
    target_curie = models.CharField(max_length=120)
    target_iri = models.CharField(max_length=500)
    target_label = models.CharField(max_length=500, blank=True)
    synonym_label = models.CharField(max_length=500)
    sentence = models.TextField(blank=True)
    ecoskos_version = models.CharField(max_length=32, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["target_curie", "synonym_label"]
        constraints = [
            models.UniqueConstraint(
                fields=["paper", "target_iri", "synonym_label"],
                condition=models.Q(paper__isnull=False),
                name="ecoskos_unique_paper_synonym",
            )
        ]

    def __str__(self):
        return f"{self.synonym_label!r} -> {self.target_curie}"
