import os

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class ProposerConfig(models.Model):
    TRIGGER_MANUAL = "manual"
    TRIGGER_ON_ASSIGNMENT = "on_assignment"
    TRIGGER_CHOICES = [
        (TRIGGER_MANUAL, "Manual"),
        (TRIGGER_ON_ASSIGNMENT, "On Assignment"),
    ]

    project = models.OneToOneField(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="llm_config",
    )
    is_enabled = models.BooleanField(default=False)
    model = models.CharField(max_length=100, default="claude-sonnet-5")
    max_tokens = models.IntegerField(default=4096)
    api_key_env_var = models.CharField(
        max_length=100,
        blank=True,
        help_text="Name of the environment variable holding the API key — never the key itself.",
    )
    trigger = models.CharField(
        max_length=20, choices=TRIGGER_CHOICES, default=TRIGGER_MANUAL
    )
    max_proposals_per_document = models.IntegerField(default=20)
    max_shots = models.IntegerField(default=5)

    def __str__(self):
        return f"ProposerConfig({self.project_id}, enabled={self.is_enabled})"

    def clean(self):
        if self.is_enabled and not self.api_key_env_var:
            raise ValidationError({"api_key_env_var": "Required when LLM is enabled."})
        if self.is_enabled and not os.environ.get(self.api_key_env_var):
            raise ValidationError(
                {"api_key_env_var": f"Env var {self.api_key_env_var!r} is not set."}
            )


class FewShotExample(models.Model):
    """A human-approved edge selected as a few-shot example for this project's
    proposal prompts — only 'complete' or 'gold' edges qualify, since a shot
    the model imitates must itself be something a human has signed off on.
    """

    ELIGIBLE_EDGE_STATUSES = ("complete", "gold")

    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="few_shot_examples",
    )
    edge = models.ForeignKey(
        "annotation.Edge",
        on_delete=models.CASCADE,
        related_name="few_shot_examples",
    )
    label = models.CharField(max_length=200, blank=True)
    selected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="selected_few_shot_examples",
    )
    selected_at = models.DateTimeField(auto_now_add=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        unique_together = [("project", "edge")]
        ordering = ["display_order", "selected_at"]

    def __str__(self):
        return self.label or f"FewShotExample(edge={self.edge_id})"

    def clean(self):
        if self.edge.status not in self.ELIGIBLE_EDGE_STATUSES:
            raise ValidationError(
                {
                    "edge": "Only complete or gold edges can be used as "
                    "few-shot examples."
                }
            )


class ProposalOutcome(models.Model):
    """What happened to one LLM-proposed edge — the acceptance-rate and
    edit-distance metrics the review queue's accept/reject actions feed.

    edge is SET_NULL rather than CASCADE on purpose: Reject hard-deletes the
    Edge (see apps.llm.views.ProposalRejectView), and a metrics row that
    vanished the instant it was written would make rejection-rate impossible
    to compute — the outcome must outlive the edge it was measured on. project
    and document are denormalized for the same reason: once edge is nulled by
    a rejection, `edge__graph__document__project` can no longer resolve, but
    the metrics dashboard (apps.llm.views.LLMMetricsView) still needs to
    group every outcome — accepted, rejected, or pending — by project and by
    document.
    """

    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="proposal_outcomes",
    )
    document = models.ForeignKey(
        "projects.Document",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="proposal_outcomes",
    )
    edge = models.OneToOneField(
        "annotation.Edge",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposal_outcome",
    )
    proposed_data = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Snapshot of the edge's data as first proposed by the LLM, before "
            "any human edit — the baseline edit_distance is measured against."
        ),
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    edit_distance = models.IntegerField(null=True, blank=True)
    time_to_review_seconds = models.IntegerField(null=True, blank=True)

    def __str__(self):
        return f"ProposalOutcome(edge={self.edge_id})"


class LLMEndpoint(models.Model):
    """One model a site admin has made available, edited in Django admin.

    The interstitial workflow offers every enabled endpoint in its model
    dropdowns, under `key`. A paper and a project's defaults store that key,
    so changing the model or credentials here takes effect for them without
    editing a config file or restarting the app.

    The API key is a secret: `profile()` never includes it, so it is not copied
    into queued jobs, paper state or exports. It is read only when a model call
    is made (`api_key_value`). `api_key_env` names an environment variable to
    read instead, for deployments that keep secrets out of the database.
    """

    BACKEND_OLLAMA = "ollama"
    BACKEND_OPENAI = "openai"
    BACKEND_ANTHROPIC = "anthropic"
    BACKEND_CHOICES = [
        (BACKEND_OLLAMA, "Ollama (OpenAI-compatible)"),
        (BACKEND_OPENAI, "OpenAI-compatible API"),
        (BACKEND_ANTHROPIC, "Anthropic"),
    ]
    EFFORT_CHOICES = [("low", "Low"), ("medium", "Medium"), ("high", "High")]

    key = models.SlugField(
        max_length=64,
        unique=True,
        help_text="Stable identifier stored on papers and project defaults. "
        "Changing it orphans those selections.",
    )
    label = models.CharField(max_length=200, help_text="Shown in model dropdowns.")
    enabled = models.BooleanField(default=True)
    backend = models.CharField(
        max_length=20, choices=BACKEND_CHOICES, default=BACKEND_OLLAMA
    )
    model = models.CharField(
        max_length=200, help_text="The provider's model name, e.g. gemma4:31b."
    )
    # Not a URLField: a bare LAN hostname (http://spark-1267:11434/v1) is the
    # common case, and Django's URL validator wants a domain with a TLD.
    base_url = models.CharField(
        max_length=500,
        blank=True,
        help_text="Required for Ollama/OpenAI-compatible endpoints, "
        "e.g. http://host:11434/v1. Leave blank for Anthropic.",
    )
    api_key = models.CharField(
        max_length=500,
        blank=True,
        help_text="Stored in the database and never displayed again. "
        "Leave blank to keep the current key.",
    )
    api_key_env = models.CharField(
        max_length=100,
        blank=True,
        help_text="Alternatively, the name of an environment variable holding "
        "the key. Used when no key is stored above.",
    )

    # Generation options. Blank means the engine's default.
    structured = models.BooleanField(
        default=True, help_text="Ask for schema-constrained (structured) output."
    )
    thinking = models.BooleanField(
        default=False, help_text="Enable thinking (OpenAI-compatible backends)."
    )
    effort = models.CharField(
        max_length=10,
        choices=EFFORT_CHOICES,
        blank=True,
        help_text="Anthropic only. Blank: high.",
    )
    temperature = models.FloatField(null=True, blank=True, help_text="Blank: 0.")
    timeout = models.PositiveIntegerField(
        null=True, blank=True, help_text="Seconds. Blank: 2700."
    )
    extract_max_tokens = models.PositiveIntegerField(
        null=True, blank=True, help_text="Blank: 64000."
    )
    annotate_max_tokens = models.PositiveIntegerField(
        null=True, blank=True, help_text="Blank: 32000."
    )

    # Site-wide interstitial defaults (a project can override them).
    default_extract = models.BooleanField(
        default=False, help_text="Default model for generating sentences."
    )
    default_annotate = models.BooleanField(
        default=False, help_text="Default model for fitting WARP statements."
    )
    default_judge = models.BooleanField(
        default=False, help_text="Default judge model. None marked: no judge."
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    DEFAULT_FLAGS = ("default_extract", "default_annotate", "default_judge")
    OPTION_FIELDS = (
        "structured",
        "thinking",
        "effort",
        "temperature",
        "timeout",
        "extract_max_tokens",
        "annotate_max_tokens",
    )

    class Meta:
        ordering = ["label"]
        verbose_name = "LLM endpoint"

    def __str__(self):
        return f"{self.label} ({self.key})"

    def clean(self):
        errors = {}
        if self.backend != self.BACKEND_ANTHROPIC and not self.base_url:
            errors["base_url"] = "Required for Ollama and OpenAI-compatible endpoints."
        elif self.base_url and not self.base_url.startswith(("http://", "https://")):
            errors["base_url"] = "Must start with http:// or https://."
        if self.key == "none":
            # The interstitial engine's word for "no judge".
            errors["key"] = "'none' is reserved."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        # Each default names one endpoint: marking this one unmarks the others.
        super().save(*args, **kwargs)
        for flag in self.DEFAULT_FLAGS:
            if getattr(self, flag):
                LLMEndpoint.objects.exclude(pk=self.pk).filter(**{flag: True}).update(
                    **{flag: False}
                )

    def profile(self) -> dict:
        """The model profile the interstitial engine takes, without secrets."""
        profile = {
            "endpoint": self.key,
            "label": self.label,
            "model": self.model,
            "backend": self.backend,
        }
        if self.base_url:
            profile["base_url"] = self.base_url
        if self.api_key_env:
            profile["api_key_env"] = self.api_key_env
        for name in self.OPTION_FIELDS:
            value = getattr(self, name)
            if value not in (None, ""):
                profile[name] = value
        return profile

    def api_key_value(self) -> str:
        """The key to call with: the stored one, else the named env var."""
        if self.api_key:
            return self.api_key
        if self.api_key_env:
            return os.environ.get(self.api_key_env, "")
        return ""
