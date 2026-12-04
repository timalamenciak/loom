"""A paper converted before documents had their own text gives its conversion
to its document, so the manual workflow's spans and the paper's passages index
the same characters (apps/documents/text.py) without converting again."""

from pathlib import Path

from django.conf import settings
from django.db import migrations
from django.utils import timezone


def adopt(apps, schema_editor):
    from apps.interstitial.engine import corpus_text
    from apps.interstitial.engine.extract_findings import conversion_path

    Paper = apps.get_model("interstitial", "InterstitialPaper")
    DocumentText = apps.get_model("documents", "DocumentText")
    root = Path(settings.MEDIA_ROOT) / "interstitial" / "papers"
    for paper in Paper.objects.exclude(assignment=None).select_related("assignment"):
        conversion = (paper.state or {}).get("converted_with")
        if not conversion:
            continue
        cache = conversion_path(
            root / paper.identifier / "article.docling.md", conversion
        )
        if not cache.is_file():
            continue
        document_id = paper.assignment.document_id
        if DocumentText.objects.filter(
            document_id=document_id, conversion=conversion
        ).exists():
            continue
        markdown = cache.read_text(encoding="utf-8")
        text = corpus_text.canonicalize(markdown)
        DocumentText.objects.create(
            document_id=document_id,
            conversion=conversion,
            status="done",
            canonical_text=text,
            markdown=markdown,
            sha256=corpus_text.text_sha256(text),
            extractor_version="docling (adopted from an interstitial paper)",
            finished_at=timezone.now(),
        )


class Migration(migrations.Migration):

    dependencies = [
        ("interstitial", "0002_drop_camo_era_papers"),
        ("documents", "0002_documenttext"),
    ]

    operations = [migrations.RunPython(adopt, migrations.RunPython.noop)]
