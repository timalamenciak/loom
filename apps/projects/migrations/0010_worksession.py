"""Move WorkSession from the annotation app into projects (state only).

Time-on-task belongs to an assignment in every workflow, and the annotation
app is being rebuilt. The table is untouched here: Django's state learns that
the model now belongs to `projects`, still on `annotation_worksession`.
annotation.0005 removes it from the annotation app's state and relabels its
content type; 0011 renames the table and its constraint.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("projects", "0009_merge_interstitial_workflow"),
        ("annotation", "0004_causalgraph_source_document"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="WorkSession",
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
                        ("started_at", models.DateTimeField(auto_now_add=True)),
                        ("ended_at", models.DateTimeField(blank=True, null=True)),
                        ("active_seconds", models.PositiveIntegerField(default=0)),
                        ("idle_seconds", models.PositiveIntegerField(default=0)),
                        ("open_seconds", models.PositiveIntegerField(default=0)),
                        (
                            "source",
                            models.CharField(
                                choices=[("auto", "Auto"), ("manual", "Manual")],
                                default="auto",
                                max_length=10,
                            ),
                        ),
                        (
                            "annotator",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.PROTECT,
                                related_name="work_sessions",
                                to=settings.AUTH_USER_MODEL,
                            ),
                        ),
                        (
                            "assignment",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="sessions",
                                to="projects.assignment",
                            ),
                        ),
                    ],
                    options={
                        "ordering": ["-started_at"],
                        "db_table": "annotation_worksession",
                        "constraints": [
                            models.UniqueConstraint(
                                condition=models.Q(("ended_at__isnull", True)),
                                fields=("assignment", "annotator"),
                                name="annotation_one_open_session",
                            )
                        ],
                    },
                ),
            ],
        ),
    ]
