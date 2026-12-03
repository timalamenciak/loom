"""The interstitial engine's model list, from the LLM endpoints an admin keeps
in Django admin (`apps.interstitial.models.LLMEndpoint`).

The engine takes a config shaped like `config/interstitial/web_models.yaml`:
`{"defaults": {extract, annotate, judge}, "models": {key: profile}}`. This
builds it from the enabled endpoints. While no endpoint is enabled, the YAML
file is still read, so a deployment keeps working until an admin adds its
first endpoint (`manage.py import_llm_endpoints` copies the file in).

API keys never enter a profile: profiles are copied into queued jobs and paper
state. `make_caller` reads the key from the endpoint when the call is made, so
a rotated key also applies to jobs already queued.
"""

from __future__ import annotations

import logging

import yaml

from apps.interstitial.engine import paths
from apps.interstitial.engine.review_service import NO_JUDGE, load_models
from apps.interstitial.models import LLMEndpoint

log = logging.getLogger("loom.interstitial")

EMPTY = {"defaults": {"judge": NO_JUDGE}, "models": {}}


def model_config() -> dict:
    endpoints = list(LLMEndpoint.objects.filter(enabled=True))
    if not endpoints:
        return file_config()
    models = {endpoint.key: endpoint.profile() for endpoint in endpoints}

    def marked(flag, fallback):
        chosen = next((e.key for e in endpoints if getattr(e, flag)), None)
        return chosen or fallback

    first = endpoints[0].key
    return {
        "defaults": {
            "extract": marked("default_extract", first),
            "annotate": marked("default_annotate", first),
            "judge": marked("default_judge", NO_JUDGE),
        },
        "models": models,
    }


def file_config() -> dict:
    """The YAML model file, or no models when it is absent or invalid."""
    try:
        return load_models(paths.models_config())
    except (OSError, ValueError, yaml.YAMLError) as exc:
        log.warning("No LLM endpoints are configured: %s", exc)
        return {"defaults": dict(EMPTY["defaults"]), "models": {}}


def make_caller(profile, step):
    """The engine's caller, with the endpoint's current key."""
    from apps.interstitial.engine.web_pipeline import make_caller as engine_caller

    key = None
    if profile.get("endpoint"):
        endpoint = LLMEndpoint.objects.filter(key=profile["endpoint"]).first()
        if endpoint is None:
            raise ValueError(
                f"The LLM endpoint {profile['endpoint']!r} no longer exists."
            )
        key = endpoint.api_key_value() or None
    return engine_caller(profile, step, api_key=key)
