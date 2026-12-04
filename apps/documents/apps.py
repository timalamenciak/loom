from django.apps import AppConfig


class DocumentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.documents"
    label = "documents"

    def ready(self):
        from apps.projects import jobs

        from . import text

        jobs.register(
            jobs.Queue(
                "conversion",
                recover=text.recover_interrupted,
                claim=text.claim,
                run=text.convert,
                describe=lambda t: f"document {t.document_id} {t.conversion} [{t.status}]",
            )
        )
