"""Give WorkSession the projects app's own table and constraint names."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0010_worksession"),
        ("annotation", "0005_move_worksession"),
    ]

    operations = [
        migrations.AlterModelTable(name="worksession", table=None),
        migrations.RemoveConstraint(
            model_name="worksession", name="annotation_one_open_session"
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
