from django.core.management.base import BaseCommand, CommandError

from apps.documents import text
from apps.projects.models import Document


class Command(BaseCommand):
    help = (
        "Queue documents for conversion to the text annotations index (the job "
        "worker, process_jobs, converts them). Abstract-only documents get their "
        "abstract at once."
    )

    def add_arguments(self, parser):
        scope = parser.add_mutually_exclusive_group(required=True)
        scope.add_argument("--project", type=int, help="every document of a project")
        scope.add_argument("--document", type=int, nargs="+", help="these documents")
        parser.add_argument(
            "--conversion",
            help="a docling heading mode (default: the default mode)",
        )

    def handle(self, *args, **options):
        documents = (
            Document.objects.filter(project_id=options["project"])
            if options["project"]
            else Document.objects.filter(pk__in=options["document"])
        )
        if not documents.exists():
            raise CommandError("No such documents.")
        counts = {}
        for document in documents:
            made = text.request(document, options["conversion"])
            state = made.status if made else "no text (no PDF or abstract)"
            counts[state] = counts.get(state, 0) + 1
        for state, count in sorted(counts.items()):
            self.stdout.write(f"{count} document(s): {state}")
