"""Copy the interstitial model file into LLM endpoints (Django admin).

    python manage.py import_llm_endpoints
    python manage.py import_llm_endpoints --file other_models.yaml --update

Each profile under `models:` becomes an endpoint with the same key, so papers
and project defaults that name it keep resolving; `defaults:` mark the default
endpoints. Keys are not copied: a profile's `api_key_env` stays a variable name.
Existing endpoints are left alone unless `--update` is given.
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.interstitial.engine import paths
from apps.interstitial.engine.review_service import load_models
from apps.interstitial.models import LLMEndpoint

FIELDS = ("model", "backend", "base_url", "api_key_env", *LLMEndpoint.OPTION_FIELDS)


class Command(BaseCommand):
    help = "Import interstitial model profiles from YAML as LLM endpoints."

    def add_arguments(self, parser):
        parser.add_argument("--file", type=Path, default=None)
        parser.add_argument(
            "--update", action="store_true", help="Overwrite existing endpoints."
        )

    def handle(self, *args, file=None, update=False, **options):
        path = file or paths.models_config()
        try:
            config = load_models(path)
        except (OSError, ValueError) as exc:
            raise CommandError(f"{path}: {exc}") from exc
        defaults = config.get("defaults", {})
        with transaction.atomic():
            for key, profile in config["models"].items():
                values = {
                    name: profile[name]
                    for name in FIELDS
                    if profile.get(name) is not None
                }
                values["label"] = profile.get("label", profile["model"])
                for step in ("extract", "annotate", "judge"):
                    values[f"default_{step}"] = defaults.get(step) == key
                endpoint = LLMEndpoint.objects.filter(key=key).first()
                if endpoint and not update:
                    self.stdout.write(f"skipped {key} (exists)")
                    continue
                endpoint = endpoint or LLMEndpoint(key=key)
                for name, value in values.items():
                    setattr(endpoint, name, value)
                endpoint.full_clean()
                endpoint.save()
                self.stdout.write(f"imported {key}")
