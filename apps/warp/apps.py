from django.apps import AppConfig


class WarpConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.warp"
    verbose_name = "WARP"

    def ready(self):
        from . import checks  # noqa: F401  (registers the WARP checks)
