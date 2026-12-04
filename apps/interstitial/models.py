import os

from django.conf import settings
from django.core.exceptions import ValidationError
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
    """A queued step of the workflow, run by the job worker (`process_jobs`).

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
