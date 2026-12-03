"""What a project owner can choose for new interstitial papers, read from the
engine's config files without loading WARP (a settings page must stay fast)."""

from __future__ import annotations

import yaml

from apps.interstitial.engine import paths
from apps.interstitial.engine.review_service import NO_JUDGE, load_models


def predicate_groups() -> list[str]:
    """The pinned WARP release's statement groups, as its pin records them."""
    try:
        pin = yaml.safe_load(paths.warp_dependency().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    return list(((pin or {}).get("expect") or {}).get("groups") or [])


def model_profiles() -> list[tuple[str, str]]:
    try:
        models = load_models(paths.models_config())["models"]
    except (OSError, ValueError, yaml.YAMLError):
        return []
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
