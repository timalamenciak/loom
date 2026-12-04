from django.apps import AppConfig


class InterstitialConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.interstitial"
    label = "interstitial"
    verbose_name = "Interstitial sentences"

    def ready(self):
        from apps.projects import jobs

        from . import services

        jobs.register(
            jobs.Queue(
                "interstitial",
                recover=services.recover_interrupted,
                claim=services.next_job,
                run=services.run_job,
                describe=lambda j: f"{j.step} for paper {j.paper.identifier} [{j.status}]",
            )
        )
