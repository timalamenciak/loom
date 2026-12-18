from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0006_project_workflow"),
    ]

    operations = [
        migrations.AddField(
            model_name="assignment",
            name="pass_status",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="document",
            name="pmid",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="project",
            name="annotation_pass",
            field=models.CharField(
                choices=[
                    ("pass1_study", "Pass 1: Study metadata & design only"),
                    ("pass2_statements", "Pass 1 + Pass 2: Studies & statements"),
                ],
                default="pass2_statements",
                max_length=24,
            ),
        ),
    ]
