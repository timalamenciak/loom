"""What a project owner can choose for new interstitial papers: WARP groups from
the pin (without loading WARP: a settings page must stay fast) and the models."""

from __future__ import annotations

import yaml

from apps.interstitial.engine import paths
from apps.interstitial.engine.review_service import NO_JUDGE


def predicate_groups() -> list[str]:
    """The pinned WARP release's statement groups, as its pin records them."""
    try:
        pin = yaml.safe_load(paths.warp_dependency().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    return list(((pin or {}).get("expect") or {}).get("groups") or [])


def model_profiles() -> list[tuple[str, str]]:
    """The enabled LLM endpoints (Django admin), else the YAML model file."""
    from apps.interstitial.endpoints import model_config

    models = model_config()["models"]
    return [
        (key, profile.get("label", profile["model"])) for key, profile in models.items()
    ]


def defaults_choices():
    """(groups, models, judges) as form choices; the first entry of each keeps
    the engine's own default."""
    keep = [("", "Engine default")]
    groups = keep + [(group, group) for group in predicate_groups()]
    models = keep + model_profiles()
    judges = keep + [(NO_JUDGE, "No judge")] + model_profiles()
    return groups, models, judges
