"""LLMEndpoint now lives in the interstitial app (see interstitial.0002)."""

from django.db import migrations


def _relabel(apps, old_app, new_app, model):
    """Move the content type (and so its permissions and admin log entries)."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    if ContentType.objects.filter(app_label=new_app, model=model).exists():
        return
    ContentType.objects.filter(app_label=old_app, model=model).update(app_label=new_app)


def forwards(apps, schema_editor):
    _relabel(apps, "llm", "interstitial", "llmendpoint")


def backwards(apps, schema_editor):
    _relabel(apps, "interstitial", "llm", "llmendpoint")


class Migration(migrations.Migration):

    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("llm", "0005_llmendpoint"),
        ("interstitial", "0002_llmendpoint"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.DeleteModel(name="LLMEndpoint")],
        ),
        migrations.RunPython(forwards, backwards),
    ]
