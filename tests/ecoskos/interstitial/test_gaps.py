"""Gap flags in the interstitial workflow: the model's, and the reviewer's.

The engine's fakes stand in for models and terminology (no network). The
gateway here finds no ENVO record for "dune", only an ineligible near miss,
so the model's grounding leaves the material of "dune height" as a gap and
grounds its attribute as usual.
"""

from __future__ import annotations

import pytest

from apps.ecoskos.models import GapFlag
from apps.interstitial import services
from apps.interstitial.engine.research import mock_models
from apps.interstitial.engine.review_service import load_models
from apps.interstitial.store import DatabaseStore
from tests.interstitial import warp_fixtures as fx
from tests.interstitial.test_loom_workflow import (
    api,
    open_and_extract,
    run_jobs,
    verify_all,
)

pytestmark = pytest.mark.django_db

MATERIAL = "template:attribute_of_environmental_material.material"


class NoDune(mock_models.FakeGateway):
    def search(self, concept, target=None):
        if concept["label"] == "dune":
            near = {
                "id": "PATO:9000099",
                "label": "dune shape",
                "definition": "A shape.",
            }
            return {
                "candidates": [dict(near, provider="ts4nfdi")],
                "errors": [],
                "searched": ["dune"],
            }
        return super().search(concept, target)


@pytest.fixture
def service(settings, tmp_path, warp_engine):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    models = tmp_path / "models.yaml"
    models.write_text(fx.MODELS_YAML, encoding="utf-8")
    built = services.build_service(
        config=load_models(models),
        store=DatabaseStore(),
        engine=fx.FakeWebPipeline(),
        warp=warp_engine,
        caller_factory=lambda profile, step: fx.mock_caller(set(), []),
        gateway_factory=lambda directory: NoDune(False),
        parser_factory=fx.FixtureParser,
    )
    services.set_service(built)
    yield built
    services.set_service(None)


def annotated(client, people, assignment):
    paper, state = open_and_extract(client, people, assignment)
    state = verify_all(client, assignment, paper, state)
    client.post(
        api(assignment, paper, "/annotate"),
        {"version": state["version"]},
        content_type="application/json",
    )
    run_jobs()
    state = client.get(api(assignment, paper)).json()
    causal = next(f for f in state["findings"] if f["sentence"] == mock_models.CAUSAL)
    return paper, state, causal


def definition(finding, node):
    records = finding["annotation"]["fragment"]["records"]
    found = next(d for d in records["node_definitions"] if d["node"] == node)
    return {f["var"]: f["value"] for f in found["fillers"]}


def test_the_model_flags_only_the_missing_sub_slot(client, people, assignment, service):
    paper, state, causal = annotated(client, people, assignment)
    flag = GapFlag.objects.get(origin="model", phrase="dune")
    assert flag.paper == paper and flag.finding_id == causal["finding_id"]
    assert flag.node_handle == "node:h2" and flag.slot_path == MATERIAL
    assert flag.sentence == mock_models.CAUSAL
    assert flag.sentence[flag.phrase_start : flag.phrase_end] == "dune"
    assert flag.source_span["quotation"]["text"]
    assert [c["id"] for c in flag.candidates] == ["PATO:9000099"]
    assert "score" in flag.candidates[0] and flag.candidates[0]["ineligible"]
    assert flag.created_by is None and flag.status == GapFlag.STATUS_OPEN
    # The attribute is grounded as usual; the material holds the placeholder.
    assert definition(causal, "node:h2") == {
        "attribute": "PATO:9000003",
        "material": flag.placeholder,
    }
    grounding = causal["annotation"]["grounding"]
    assert grounding["proposals"] == []
    # Running the step again does not double the flag.
    services.gaps.sync_model(paper, services.get_service().read(paper.identifier))
    assert GapFlag.objects.filter(phrase="dune").count() == 1


def test_a_reviewer_confirms_flags_and_chooses_terms(
    client, people, assignment, service
):
    paper, state, causal = annotated(client, people, assignment)
    finding = causal["finding_id"]
    model_flag = GapFlag.objects.get(origin="model", phrase="dune")
    # Flagging the slot the model flagged confirms that flag.
    response = client.post(
        api(assignment, paper, f"/findings/{finding}/gap"),
        {
            "version": state["version"],
            "node": "node:h2",
            "var": "material",
            "phrase": "dune",
            "note": "a landform, not a material",
            "searches": ["dune", "foredune"],
            "candidates": [{"id": "ENVO:9000004", "label": "dune"}],
        },
        content_type="application/json",
    )
    assert response.status_code == 200, response.json()
    assert response.json()["flag"]["key"] == model_flag.key
    model_flag.refresh_from_db()
    assert model_flag.confirmed_by == people["writer"]
    assert model_flag.note == "a landform, not a material"
    assert "foredune" in model_flag.searches
    # A reviewer flags another sub-slot: the phrase they selected, at that slot.
    state = client.get(api(assignment, paper)).json()
    response = client.post(
        api(assignment, paper, f"/findings/{finding}/gap"),
        {
            "version": state["version"],
            "node": "node:h1",
            "var": "action",
            "phrase": "Planting",
        },
        content_type="application/json",
    )
    made = response.json()
    assert made["placed"] is True
    flag = GapFlag.objects.get(key=made["flag"]["key"])
    assert flag.origin == "annotator" and flag.slot_path.endswith(".action")
    assert (flag.phrase_start, flag.phrase_end) == (0, len("Planting"))
    causal = next(f for f in made["state"]["findings"] if f["finding_id"] == finding)
    assert definition(causal, "node:h1") == {
        "action": flag.placeholder,
        "taxon": "NCBITaxon:9000002",
    }
    # Choosing a term for the model's gap resolves it, and the check accepts it.
    state = made["state"]
    response = client.post(
        api(assignment, paper, f"/findings/{finding}/term"),
        {
            "version": state["version"],
            "node": "node:h2",
            "var": "material",
            "id": "ENVO:9000004",
            "label": "dune",
            "provider": "ols",
        },
        content_type="application/json",
    )
    assert response.status_code == 200, response.json()
    causal = next(f for f in response.json()["findings"] if f["finding_id"] == finding)
    assert definition(causal, "node:h2")["material"] == "ENVO:9000004"
    problems = causal["annotation"]["validation"].get("identifier_problems") or []
    assert not [p for p in problems if p["value"] == "ENVO:9000004"]
    model_flag.refresh_from_db()
    assert model_flag.status == GapFlag.STATUS_RESOLVED
    assert model_flag.resolved_value == "ENVO:9000004"


def test_the_picker_endpoint_and_refusals(client, people, assignment, service):
    paper, state, causal = annotated(client, people, assignment)
    found = client.get(
        api(assignment, paper, "/terms"),
        {"target": MATERIAL, "q": "dune", "online": "0"},
    )
    assert found.status_code == 200 and "candidates" in found.json()
    bad = client.get(api(assignment, paper, "/terms"), {"target": "Nope.no", "q": "x"})
    assert bad.status_code == 400
    finding = causal["finding_id"]
    no_phrase = client.post(
        api(assignment, paper, f"/findings/{finding}/gap"),
        {
            "version": state["version"],
            "node": "node:h2",
            "var": "material",
            "phrase": "",
        },
        content_type="application/json",
    )
    assert no_phrase.status_code == 400
    no_term = client.post(
        api(assignment, paper, f"/findings/{finding}/term"),
        {"version": state["version"], "node": "node:h2", "var": "material", "id": ""},
        content_type="application/json",
    )
    assert no_term.status_code == 400


def test_a_curator_maps_the_models_gap_and_undoes_it(
    client, people, assignment, service
):
    from apps.ecoskos import clusters, curation

    paper, state, causal = annotated(client, people, assignment)
    flag = GapFlag.objects.get(origin="model", phrase="dune")
    clusters.recluster(assignment.project)
    flag.refresh_from_db()
    action = curation.map_to_term(
        flag.cluster, people["owner"], "ENVO:9000004", "dune", "ols"
    )
    state = services.get_service().read(paper.identifier)
    finding = next(
        f for f in state["findings"] if f["finding_id"] == causal["finding_id"]
    )
    assert definition(finding, "node:h2")["material"] == "ENVO:9000004"
    flag.refresh_from_db()
    assert flag.status == GapFlag.STATUS_RESOLVED
    curation.revert(action, people["owner"])
    state = services.get_service().read(paper.identifier)
    finding = next(
        f for f in state["findings"] if f["finding_id"] == causal["finding_id"]
    )
    assert definition(finding, "node:h2")["material"] == flag.placeholder
    flag.refresh_from_db()
    assert flag.status == GapFlag.STATUS_OPEN
