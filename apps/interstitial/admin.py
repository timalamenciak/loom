import os

from django import forms
from django.contrib import admin

from .models import InterstitialJob, InterstitialPaper, LLMEndpoint


@admin.register(InterstitialPaper)
class InterstitialPaperAdmin(admin.ModelAdmin):
    """Read-only: papers change only through the workflow, which audits it."""

    list_display = ["identifier", "assignment", "predicate_group", "busy", "updated_at"]
    list_filter = ["busy", "predicate_group"]
    search_fields = ["identifier", "assignment__document__title"]
    readonly_fields = [
        "identifier",
        "assignment",
        "state",
        "predicate_group",
        "busy",
        "warp_commit",
        "created_at",
        "updated_at",
    ]

    def has_add_permission(self, request):
        return False


@admin.register(InterstitialJob)
class InterstitialJobAdmin(admin.ModelAdmin):
    list_display = ["pk", "paper", "step", "status", "requested_by", "created_at"]
    list_filter = ["status", "step"]
    readonly_fields = [
        "paper",
        "step",
        "profile",
        "status",
        "requested_by",
        "error",
        "created_at",
        "started_at",
        "finished_at",
    ]

    def has_add_permission(self, request):
        return False


class LLMEndpointForm(forms.ModelForm):
    """The API key is write-only: the field never shows the stored value, a
    blank submission keeps it, and `clear_api_key` removes it."""

    api_key = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
        help_text=LLMEndpoint._meta.get_field("api_key").help_text,
    )
    clear_api_key = forms.BooleanField(
        required=False, label="Remove the stored API key"
    )

    class Meta:
        model = LLMEndpoint
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("clear_api_key"):
            cleaned["api_key"] = ""
        elif not cleaned.get("api_key") and self.instance.pk:
            cleaned["api_key"] = self.instance.api_key
        # Assigned to the instance before model validation runs.
        self.instance.api_key = cleaned["api_key"]
        return cleaned


@admin.register(LLMEndpoint)
class LLMEndpointAdmin(admin.ModelAdmin):
    form = LLMEndpointForm
    list_display = [
        "label",
        "key",
        "backend",
        "model",
        "enabled",
        "has_credentials",
        "defaults",
    ]
    list_filter = ["enabled", "backend"]
    list_editable = ["enabled"]
    search_fields = ["label", "key", "model", "base_url"]
    prepopulated_fields = {"key": ("label",)}
    fieldsets = [
        (None, {"fields": ["label", "key", "enabled"]}),
        ("Endpoint", {"fields": ["backend", "model", "base_url"]}),
        (
            "Credentials",
            {
                "fields": ["api_key", "clear_api_key", "api_key_env"],
                "description": "Ollama needs no key. For Anthropic, a blank key "
                "falls back to the ANTHROPIC_API_KEY environment variable.",
            },
        ),
        (
            "Generation options",
            {
                "fields": [
                    "structured",
                    "thinking",
                    "effort",
                    "temperature",
                    "timeout",
                    "extract_max_tokens",
                    "annotate_max_tokens",
                ],
                "classes": ["collapse"],
            },
        ),
        (
            "Interstitial defaults",
            {"fields": ["default_extract", "default_annotate", "default_judge"]},
        ),
    ]

    @admin.display(boolean=True, description="Key")
    def has_credentials(self, obj):
        if obj.backend == LLMEndpoint.BACKEND_OLLAMA:
            return None
        return bool(
            obj.api_key_value()
            or (
                obj.backend == LLMEndpoint.BACKEND_ANTHROPIC
                and os.environ.get("ANTHROPIC_API_KEY")
            )
        )

    @admin.display(description="Default for")
    def defaults(self, obj):
        names = [
            flag.removeprefix("default_")
            for flag in LLMEndpoint.DEFAULT_FLAGS
            if getattr(obj, flag)
        ]
        return ", ".join(names) or "—"
