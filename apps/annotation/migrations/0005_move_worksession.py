"""WorkSession now lives in the projects app (see projects.0010)."""

from django.db import migrations


def _relabel(apps, old_app, new_app, model):
    """Move the content type (and so its permissions and admin log entries)."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    if ContentType.objects.filter(app_label=new_app, model=model).exists():
        return
    ContentType.objects.filter(app_label=old_app, model=model).update(
        app_label=new_app
    )


def forwards(apps, schema_editor):
    _relabel(apps, "annotation", "projects", "worksession")


def backwards(apps, schema_editor):
    _relabel(apps, "projects", "annotation", "worksession")


class Migration(migrations.Migration):

    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("annotation", "0004_causalgraph_source_document"),
        ("projects", "0010_worksession"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.DeleteModel(name="WorkSession")],
        ),
        migrations.RunPython(forwards, backwards),
    ]
