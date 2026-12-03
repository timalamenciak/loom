"""Rename llm_llmendpoint to the interstitial app's own table name."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("interstitial", "0002_llmendpoint"),
        ("llm", "0006_move_llmendpoint"),
    ]

    operations = [
        migrations.AlterModelTable(name="llmendpoint", table=None),
    ]
