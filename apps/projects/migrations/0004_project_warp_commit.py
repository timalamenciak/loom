"""Each project pins a WARP release: existing projects take the registry's
default, as new ones do."""

from django.db import migrations, models

import apps.projects.models


def pin_default(apps, schema_editor):
    from apps.warp.pins import default_commit

    commit = default_commit()
    if commit:
        apps.get_model("projects", "Project").objects.filter(warp_commit="").update(
            warp_commit=commit
        )


class Migration(migrations.Migration):

    dependencies = [("projects", "0003_workflow_manual")]

    operations = [
        migrations.AddField(
            model_name="project",
            name="warp_commit",
            field=models.CharField(
                blank=True,
                default=apps.projects.models.default_warp_commit,
                max_length=40,
            ),
        ),
        migrations.RunPython(pin_default, migrations.RunPython.noop),
    ]
