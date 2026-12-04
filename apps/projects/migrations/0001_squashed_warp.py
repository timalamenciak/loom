"""The projects app's schema as of the WARP-only release, replacing the CAMO-era
migrations. A database that applied all of those is treated as having applied
this; a new database runs it. CAMO data is dropped by projects.0002.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    replaces = [
        ("projects", "0001_initial"),
        ("projects", "0002_assignment_graph"),
        ("projects", "0003_project_configuration"),
        ("projects", "0004_project_rollup"),
        ("projects", "0005_project_hidden_slots"),
        ("projects", "0006_document_canonical_markdown"),
        ("projects", "0007_interstitial_workflow"),
        ("projects", "0007_remove_project_source_document_rollup"),
        ("projects", "0008_assignment_has_validation_issues_and_more"),
        ("projects", "0009_merge_interstitial_workflow"),
        ("projects", "0010_worksession"),
        ("projects", "0011_worksession_table"),
    ]

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Project",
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
                ("name", models.CharField(max_length=255)),
                ("description", models.TextField(blank=True)),
                (
                    "interstitial_enabled",
                    models.BooleanField(
                        default=False,
                        help_text="Allow assignments in the model-assisted interstitial sentences workflow.",
                    ),
                ),
                ("interstitial_settings", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="owned_projects",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
        migrations.CreateModel(
            name="Document",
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
                    "source",
                    models.CharField(
                        choices=[
                            ("pdf_upload", "PDF Upload"),
                            ("ris_import", "RIS Import"),
                            ("manual", "Manual"),
                        ],
                        max_length=20,
                    ),
                ),
                (
                    "pdf_file",
                    models.FileField(blank=True, null=True, upload_to="pdfs/"),
                ),
                ("sha256", models.CharField(blank=True, max_length=64, null=True)),
                ("canonical_text", models.TextField(blank=True, null=True)),
                ("page_map", models.JSONField(blank=True, null=True)),
                ("canonical_markdown", models.TextField(blank=True, null=True)),
                ("title", models.TextField()),
                ("authors", models.JSONField(default=list)),
                ("year", models.IntegerField(blank=True, null=True)),
                (
                    "doi",
                    models.CharField(
                        blank=True, db_index=True, max_length=512, null=True
                    ),
                ),
                ("journal", models.CharField(blank=True, max_length=512)),
                ("abstract", models.TextField(blank=True)),
                ("ris_raw", models.JSONField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "project",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="documents",
                        to="projects.project",
                    ),
                ),
            ],
            options={
                "ordering": ["title"],
            },
        ),
        migrations.CreateModel(
            name="Assignment",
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
                ("assigned_at", models.DateTimeField(auto_now_add=True)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("assigned", "Assigned"),
                            ("in_progress", "In progress"),
                            ("submitted", "Submitted"),
                            ("reviewed", "Reviewed"),
                            ("returned", "Returned"),
                        ],
                        default="assigned",
                        max_length=20,
                    ),
                ),
                ("has_validation_issues", models.BooleanField(default=False)),
                ("validation_issues", models.JSONField(blank=True, default=list)),
                (
                    "workflow",
                    models.CharField(
                        choices=[
                            ("manual", "Manual WARP annotation"),
                            ("interstitial", "Interstitial sentences"),
                        ],
                        default="manual",
                        max_length=20,
                    ),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "annotator",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assignments",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "assigned_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assignments_given",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "document",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="assignments",
                        to="projects.document",
                    ),
                ),
                (
                    "project",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="assignments",
                        to="projects.project",
                    ),
                ),
            ],
            options={
                "ordering": ["-assigned_at"],
            },
        ),
        migrations.CreateModel(
            name="ProjectMembership",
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
                    "role",
                    models.CharField(
                        choices=[
                            ("admin", "Admin"),
                            ("reviewer", "Reviewer"),
                            ("annotator", "Annotator"),
                        ],
                        default="annotator",
                        max_length=20,
                    ),
                ),
                (
                    "workflow",
                    models.CharField(
                        choices=[
                            ("manual", "Manual WARP annotation"),
                            ("interstitial", "Interstitial sentences"),
                        ],
                        default="manual",
                        max_length=20,
                    ),
                ),
                ("added_at", models.DateTimeField(auto_now_add=True)),
                (
                    "project",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="memberships",
                        to="projects.project",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="project_memberships",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["role", "user__username"],
            },
        ),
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
            },
        ),
        migrations.AddConstraint(
            model_name="document",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("doi__isnull", False), models.Q(("doi", ""), _negated=True)
                ),
                fields=("project", "doi"),
                name="unique_document_doi_per_project",
            ),
        ),
        migrations.AlterUniqueTogether(
            name="assignment",
            unique_together={("document", "annotator")},
        ),
        migrations.AlterUniqueTogether(
            name="projectmembership",
            unique_together={("project", "user")},
        ),
        migrations.AddConstraint(
            model_name="worksession",
            constraint=models.UniqueConstraint(
                condition=models.Q(("ended_at__isnull", True)),
                fields=("assignment", "annotator"),
                name="projects_one_open_session",
            ),
        ),
    ]
