from django.core.management.base import BaseCommand

from apps.documents import bibliography
from apps.documents.models import DocumentText
from apps.projects.models import Document


class Command(BaseCommand):
    help = (
        "Look converted PDF uploads up in Crossref and apply the fields it "
        "establishes (title, authors, year, journal, DOI). For documents "
        "converted before the lookup ran on conversion."
    )

    def add_arguments(self, parser):
        parser.add_argument("--project", type=int, help="Only this project's documents")
        parser.add_argument("--document", type=int, help="Only this document")

    def handle(self, *args, **options):
        documents = Document.objects.filter(
            source=Document.SOURCE_PDF_UPLOAD,
            texts__status=DocumentText.STATUS_DONE,
        ).distinct()
        if options["project"]:
            documents = documents.filter(project=options["project"])
        if options["document"]:
            documents = documents.filter(pk=options["document"])
        updated = 0
        for document in documents.select_related("project"):
            text = document.texts.filter(status=DocumentText.STATUS_DONE).first()
            changes = bibliography.fill_in(document, text.markdown)
            if changes:
                updated += 1
                fields = ", ".join(changes)
                self.stdout.write(f"#{document.pk} {document.title[:70]} ({fields})")
        self.stdout.write(
            self.style.SUCCESS(f"Updated {updated} of {documents.count()} document(s).")
        )
