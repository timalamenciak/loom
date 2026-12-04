"""Delete interstitial papers saved in the CAMO era (no review-state format).

Loom no longer reads them (review_state.upgrade refuses them). Archive them
first with `dump_camo_archive` on the camo-final release; this refuses to run
while such rows exist unless LOOM_CAMO_DATA_ARCHIVED is set. Their working
files under MEDIA_ROOT are left for `manage.py interstitial prune_paper_dirs`.
"""

import os

from django.db import migrations


def drop_camo_era_papers(apps, schema_editor):
    paper = apps.get_model("interstitial", "InterstitialPaper")
    old = [
        row.pk
        for row in paper.objects.only("pk", "state")
        if not (row.state or {}).get("format")
    ]
    if not old:
        return
    if not os.environ.get("LOOM_CAMO_DATA_ARCHIVED"):
        raise RuntimeError(
            f"{len(old)} interstitial paper(s) were saved in the CAMO era and would be "
            "deleted. Archive them first (docs/upgrade-to-warp.md), then run migrate "
            "with LOOM_CAMO_DATA_ARCHIVED=1."
        )
    paper.objects.filter(pk__in=old).delete()


class Migration(migrations.Migration):

    dependencies = [("interstitial", "0003_llmendpoint_table")]

    operations = [
        migrations.RunPython(drop_camo_era_papers, migrations.RunPython.noop),
    ]
