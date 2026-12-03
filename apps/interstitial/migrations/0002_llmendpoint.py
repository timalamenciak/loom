"""Move LLMEndpoint from apps.llm into the interstitial app (state only).

The interstitial workflow is the only user of LLM endpoints, and apps.llm is
being removed. The table is untouched here: this migration only teaches
Django's state that the model now belongs to `interstitial`, still on
`llm_llmendpoint`. llm.0006 removes it from the llm app's state and relabels
its content type; 0003 then renames the table.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("interstitial", "0001_initial"),
        ("llm", "0005_llmendpoint"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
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
                            models.FloatField(
                                blank=True, help_text="Blank: 0.", null=True
                            ),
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
                        "db_table": "llm_llmendpoint",
                    },
                ),
            ],
        ),
    ]
