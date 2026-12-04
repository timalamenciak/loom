"""The interstitial app's schema as of the WARP-only release, replacing the CAMO-era
migrations. A database that applied all of those is treated as having applied
this; a new database runs it. CAMO data is dropped by projects.0002.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    replaces = [
        ("interstitial", "0001_initial"),
        ("interstitial", "0002_llmendpoint"),
        ("interstitial", "0003_llmendpoint_table"),
    ]

    dependencies = [
        ("projects", "0001_squashed_warp"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="LLMEndpoint",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "key",
                    models.SlugField(
                        help_text="Stable identifier stored on papers and project defaults. Changing it orphans those selections.",
                        max_length=64,
                        unique=True,
                    ),
                ),
                (
                    "label",
                    models.CharField(
                        help_text="Shown in model dropdowns.", max_length=200
                    ),
                ),
                ("enabled", models.BooleanField(default=True)),
                (
                    "backend",
                    models.CharField(
                        choices=[
                            ("ollama", "Ollama (OpenAI-compatible)"),
                            ("openai", "OpenAI-compatible API"),
                            ("anthropic", "Anthropic"),
                        ],
                        default="ollama",
                        max_length=20,
                    ),
                ),
                (
                    "model",
                    models.CharField(
                        help_text="The provider's model name, e.g. gemma4:31b.",
                        max_length=200,
                    ),
                ),
                (
                    "base_url",
                    models.CharField(
                        blank=True,
                        help_text="Required for Ollama/OpenAI-compatible endpoints, e.g. http://host:11434/v1. Leave blank for Anthropic.",
                        max_length=500,
                    ),
                ),
                (
                    "api_key",
                    models.CharField(
                        blank=True,
                        help_text="Stored in the database and never displayed again. Leave blank to keep the current key.",
                        max_length=500,
                    ),
                ),
                (
                    "api_key_env",
                    models.CharField(
                        blank=True,
                        help_text="Alternatively, the name of an environment variable holding the key. Used when no key is stored above.",
                        max_length=100,
                    ),
                ),
                (
                    "structured",
                    models.BooleanField(
                        default=True,
                        help_text="Ask for schema-constrained (structured) output.",
                    ),
                ),
                (
                    "thinking",
                    models.BooleanField(
                        default=False,
                        help_text="Enable thinking (OpenAI-compatible backends).",
                    ),
                ),
                (
                    "effort",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("low", "Low"),
                            ("medium", "Medium"),
                            ("high", "High"),
                        ],
                        help_text="Anthropic only. Blank: high.",
                        max_length=10,
                    ),
                ),
                (
                    "temperature",
                    models.FloatField(blank=True, help_text="Blank: 0.", null=True),
                ),
                (
                    "timeout",
                    models.PositiveIntegerField(
                        blank=True, help_text="Seconds. Blank: 2700.", null=True
                    ),
                ),
                (
                    "extract_max_tokens",
                    models.PositiveIntegerField(
                        blank=True, help_text="Blank: 64000.", null=True
                    ),
                ),
                (
                    "annotate_max_tokens",
                    models.PositiveIntegerField(
                        blank=True, help_text="Blank: 32000.", null=True
                    ),
                ),
                (
                    "default_extract",
                    models.BooleanField(
                        default=False,
                        help_text="Default model for generating sentences.",
                    ),
                ),
                (
                    "default_annotate",
                    models.BooleanField(
                        default=False,
                        help_text="Default model for fitting WARP statements.",
                    ),
                ),
                (
                    "default_judge",
                    models.BooleanField(
                        default=False,
                        help_text="Default judge model. None marked: no judge.",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "LLM endpoint",
                "ordering": ["label"],
            },
        ),
        migrations.CreateModel(
            name="InterstitialPaper",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("identifier", models.CharField(max_length=32, unique=True)),
                ("state", models.JSONField(default=dict)),
                ("predicate_group", models.CharField(blank=True, max_length=50)),
                ("busy", models.BooleanField(default=False)),
                ("warp_commit", models.CharField(blank=True, max_length=40)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "assignment",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="interstitial_paper",
                        to="projects.assignment",
                    ),
                ),
            ],
            options={
                "ordering": ["-updated_at"],
            },
        ),
        migrations.CreateModel(
            name="InterstitialJob",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("step", models.CharField(max_length=20)),
                ("profile", models.JSONField(blank=True, null=True)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("running", "Running"),
                            ("done", "Done"),
                            ("failed", "Failed"),
                        ],
                        db_index=True,
                        default="pending",
                        max_length=10,
                    ),
                ),
                ("error", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                (
                    "requested_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="interstitial_jobs",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "paper",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="jobs",
                        to="interstitial.interstitialpaper",
                    ),
                ),
            ],
            options={
                "ordering": ["created_at"],
            },
        ),
    ]
