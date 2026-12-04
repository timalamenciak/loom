"""The documents app's schema as of the WARP-only release, replacing the CAMO-era
migrations. A database that applied all of those is treated as having applied
this; a new database runs it. CAMO data is dropped by projects.0002.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    replaces = [
        ("documents", "0001_initial"),
        ("documents", "0002_span_integrity"),
        ("documents", "0003_textspan_text_source"),
        ("documents", "0004_span_node_edge_m2m"),
        ("documents", "0005_alter_textspan_options"),
    ]

    dependencies = [
        ("projects", "0001_squashed_warp"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TextSpan",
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
                ("start_char", models.IntegerField()),
                ("end_char", models.IntegerField()),
                ("text", models.TextField(blank=True)),
                (
                    "text_source",
                    models.CharField(default="canonical_text", max_length=20),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="created_spans",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "document",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="spans",
                        to="projects.document",
                    ),
                ),
            ],
            options={
                "ordering": ["start_char", "created_at"],
                "indexes": [
                    models.Index(
                        fields=["document", "start_char", "end_char"],
                        name="documents_t_documen_7414e6_idx",
                    )
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("start_char__gte", 0)),
                        name="documents_span_start_nonnegative",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("end_char__gt", models.F("start_char"))),
                        name="documents_span_end_after_start",
                    ),
                ],
            },
        ),
    ]
