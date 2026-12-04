"""What a project owner can choose for new interstitial papers: the WARP groups
of the project's release (from its manifest, without loading WARP: a settings
page must stay fast) and the models."""

from __future__ import annotations

from apps.interstitial.engine.review_service import NO_JUDGE
from apps.warp import pins


def predicate_groups(project) -> list[str]:
    """The project's WARP release's statement groups."""
    return pins.groups_for(project)


def model_profiles() -> list[tuple[str, str]]:
    """The enabled LLM endpoints (Django admin), else the YAML model file."""
    from apps.interstitial.endpoints import model_config

    models = model_config()["models"]
    return [
        (key, profile.get("label", profile["model"])) for key, profile in models.items()
    ]


def defaults_choices(project):
    """(groups, models, judges) as form choices; the first entry of each keeps
    the engine's own default."""
    keep = [("", "Engine default")]
    groups = keep + [(group, group) for group in predicate_groups(project)]
    models = keep + model_profiles()
    judges = keep + [(NO_JUDGE, "No judge")] + model_profiles()
    return groups, models, judges
