"""Shared ecoskos fixtures: a small active release of prototype terms."""

from __future__ import annotations

import json

import pytest

from apps.ecoskos import contract, services

NS = contract.NAMESPACE
PATO = "http://purl.obolibrary.org/obo/PATO_"


def concept(n, label, status, *, replaced=None, deprecated=False, **extra):
    return {
        "id": f"ecoskos:{n:07d}",
        "iri": f"{NS}{n:07d}",
        "label": label,
        "alt_labels": extra.get("alt", []),
        "definition": extra.get("definition", f"A test term: {label}."),
        "scope_note": extra.get("scope"),
        "status": status,
        "deprecated": deprecated,
        "replaced_by": replaced,
        "broader": [],
        "exact_match": [],
        "close_match": [],
        "broad_match": extra.get("broad", []),
        "target_ontology": extra.get("target"),
        "linked_issues": [],
        "created": "2026-01-10",
        "modified": None,
        "source": None,
    }


# Fits a quality slot (PATO); fits an environment slot only (ENVO); fits
# every slot (says nothing); fits a quality slot through broad_match; a
# replacement chain to an upstream PATO term; one to a prototype term; and a
# rejected term.
CONCEPTS = [
    concept(
        11,
        "garlic mustard performance",
        "proposed",
        target="PATO",
        scope="How well an invasive plant does where it is",
    ),
    concept(12, "woodlot edge", "submitted", target="ENVO"),
    concept(13, "canopy openness", "proposed"),
    concept(14, "openness of the canopy", "submitted", broad=[PATO + "0000001"]),
    concept(15, "stem vigor", "deprecated", replaced=f"{NS}0000016", deprecated=True),
    concept(16, "stem vigour", "deprecated", replaced=f"{NS}0000017", deprecated=True),
    concept(17, "stem vigour index", "accepted", replaced=PATO + "0000001"),
    concept(
        18,
        "mustard performance",
        "deprecated",
        replaced=f"{NS}0000011",
        deprecated=True,
    ),
    concept(19, "restoration vibe", "rejected"),
]


@pytest.fixture
def ecoskos_release(db, tmp_path, django_user_model):
    user = django_user_model.objects.create_user("curator", password="pw")
    path = tmp_path / "loom.json"
    path.write_text(
        json.dumps(
            {
                "scheme": "https://w3id.org/ecoskos",
                "version": "0.5.0",
                "generated": "2026-05-01T00:00:00Z",
                "concepts": CONCEPTS,
            }
        )
    )
    return services.import_release(
        services.plan_import(str(path)), by=user, activate=True
    )
