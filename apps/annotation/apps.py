from django.apps import AppConfig


class AnnotationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.annotation"
    label = "annotation"

    def ready(self):
        from apps.projects import jobs

        from . import checking

        jobs.register(
            jobs.Queue(
                "annotation",
                recover=checking.recover_interrupted,
                claim=checking.claim,
                run=checking.run,
                describe=lambda s: f"annotation set {s.pk} check [{s.check_status}]",
            )
        )
