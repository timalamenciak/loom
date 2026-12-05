"""Gap flags in the manual workflow, and converting legacy values into flags."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse

from apps.annotation import services
from apps.annotation.models import Node, Statement
from apps.audit.models import AuditEvent
from apps.ecoskos import gaps
from apps.ecoskos.models import GapFlag
from apps.interstitial.models import InterstitialPaper
from tests.annotation.conftest import span

pytestmark = pytest.mark.django_db

TEMPLATE = "attribute_of_population"
QUALITY = f"template:{TEMPLATE}.attribute"


def flag_by_click(client, aset, **extra):
    data = {
        "target": QUALITY,
        "phrase": "grass biomass",
        "note": "",
        "searches": json.dumps(["grass biomass", "biomass"]),
        "candidates": json.dumps(
            [{"id": f"PATO:91000{i:02d}", "label": f"near miss {i}"} for i in range(8)]
        ),
        **extra,
    }
    response = client.post(reverse("annotation-gap-flag", args=[aset.pk]), data)
    assert response.status_code == 200, response.content
    return response.json()


def node_data(attribute, taxon="NCBITaxon:9000002", term="TODO:grass"):
    return {
        "name": "grass biomass",
        "entity_term": term,
        "definition__template": TEMPLATE,
        "definition__fillers__0__var": "attribute",
        "definition__fillers__0__value": attribute,
        "definition__fillers__1__var": "taxon",
        "definition__fillers__1__value": taxon,
    }


def test_one_click_creates_a_flag_with_what_the_annotator_saw(
    client, aset, people, ecoskos_release
):
    client.force_login(people["annie"])
    made = flag_by_click(client, aset, note="It is the grass, not the plot")
    flag = GapFlag.objects.get(key=made["key"])
    assert made["placeholder"] == f"TODO:gap-{flag.key}"
    assert flag.origin == "annotator" and flag.status == GapFlag.STATUS_OPEN
    assert flag.created_by == people["annie"] and flag.workflow == "manual"
    assert flag.document == aset.assignment.document
    assert flag.slot_path == QUALITY
    assert flag.slot_type["allowed_prefixes"] == ["PATO", "OBA", "ecoskos"]
    assert (
        flag.phrase == "grass biomass" and flag.note == "It is the grass, not the plot"
    )
    assert flag.searches == ["grass biomass", "biomass"]
    assert [c["id"] for c in flag.candidates] == [
        f"PATO:91000{i:02d}" for i in range(5)
    ]
    assert flag.ecoskos_version == "0.5.0"
    assert AuditEvent.objects.filter(action="gap.flag", target_id=str(flag.pk)).exists()


def test_a_flag_needs_a_phrase_and_a_real_slot(client, aset, people):
    client.force_login(people["annie"])
    url = reverse("annotation-gap-flag", args=[aset.pk])
    assert client.post(url, {"target": QUALITY, "phrase": " "}).status_code == 400
    assert client.post(url, {"target": "Nope.no", "phrase": "x"}).status_code == 400
    assert (
        client.post(
            url, {"target": QUALITY, "phrase": "x", "searches": "{"}
        ).status_code
        == 400
    )


def test_only_the_missing_sub_slot_is_flagged_and_the_statement_saves(
    client, aset, people
):
    user = people["annie"]
    client.force_login(user)
    services.select_term(aset, user, {"id": "NCBITaxon:9000002", "label": "Poa"})
    made = flag_by_click(client, aset)
    grass = services.create_node(
        aset,
        user,
        node_data(made["placeholder"]),
        [span(aset, user, "grass biomass").pk],
    )
    flag = GapFlag.objects.get(key=made["key"])
    assert flag.node == grass  # tied to the node when it is saved
    assert flag.sentence == "grass biomass"
    assert (flag.phrase_start, flag.phrase_end) == (0, len("grass biomass"))
    assert flag.source_span["ranges"]
    fillers = {f["var"]: f["value"] for f in grass.definition["fillers"]}
    assert fillers == {"attribute": made["placeholder"], "taxon": "NCBITaxon:9000002"}
    assert GapFlag.objects.count() == 1  # the taxon was grounded, not flagged
    nitrogen = services.create_node(
        aset, user, {"name": "nitrogen addition", "entity_term": "TODO:nitrogen"}
    )
    statement = services.create_statement(
        aset,
        user,
        "causal",
        {"subject": nitrogen.handle, "predicate": "causes", "object": grass.handle},
        [span(aset, user, "Nitrogen addition increased").pk],
    )
    # Partially grounded: it passes its check and nothing blocks the work.
    assert statement.validation["valid"], statement.validation
    assert statement.validation["gaps"] == [flag.key]
    services.advance(statement, user, Statement.STATUS_COMPLETE, as_role="annotator")
    panel = client.get(
        reverse(
            "annotate", args=[aset.assignment.project.pk, aset.assignment.document.pk]
        )
    )
    assert "partially grounded" in panel.content.decode()


def test_replacing_the_placeholder_with_a_term_resolves_the_flag(client, aset, people):
    user = people["annie"]
    client.force_login(user)
    made = flag_by_click(client, aset)
    grass = services.create_node(aset, user, node_data(made["placeholder"]))
    services.select_term(aset, user, {"id": "PATO:9100001", "label": "biomass"})
    services.update_node(grass, user, node_data("PATO:9100001"))
    flag = GapFlag.objects.get(key=made["key"])
    assert flag.status == GapFlag.STATUS_RESOLVED
    assert flag.resolved_value == "PATO:9100001" and flag.resolved_by == user
    assert AuditEvent.objects.filter(action="gap.resolve").exists()


def test_helpers():
    assert gaps.keys_in({"a": ["TODO:gap-0123456789abcdef", "TODO:x"]}) == [
        "0123456789abcdef"
    ]
    assert gaps.partially_grounded({"v": "TODO:gap-0123456789abcdef"})
    assert not gaps.partially_grounded({"v": "TODO:gap"})
    assert gaps.locate("Mustard", "garlic mustard spread") == (7, 14)
    assert gaps.locate("absent", "garlic mustard") == (None, None)


# ── legacy values ────────────────────────────────────────────────────────────


@pytest.fixture
def legacy(aset, people):
    """A node whose entity_term is source wording, one with a TODO: filler, a
    statement over them, and an interstitial annotation grounded before gaps."""
    user = people["annie"]
    services.select_term(aset, user, {"id": "NCBITaxon:9000002", "label": "Poa"})
    words = services.create_node(
        aset,
        user,
        {"name": "nitrogen addition", "entity_term": "nitrogen addition"},
        [span(aset, user, "Nitrogen addition").pk],
    )
    todo = services.create_node(
        aset, user, node_data("TODO:grass_biomass", term="NCBITaxon:9000002")
    )
    statement = services.create_statement(
        aset,
        user,
        "causal",
        {"subject": words.handle, "predicate": "causes", "object": todo.handle},
        [span(aset, user, "Nitrogen addition increased").pk],
    )
    sentence = "Grazing reduced shrub cover in the woodlot."
    InterstitialPaper.objects.create(
        identifier="ab" * 16,
        assignment=aset.assignment,
        state={
            "findings": [
                {
                    "finding_id": "f1",
                    "sentence": sentence,
                    "source_span": {"text": sentence, "section": "results"},
                    "annotation": {
                        "grounding": {
                            "version": "warp-grounding/3",
                            "unresolved": [
                                {
                                    "label": "shrub cover",
                                    "target": "template:x.attribute",
                                    "why": "held",
                                }
                            ],
                        }
                    },
                }
            ]
        },
    )
    return words, todo, statement


def run(*args):
    out = StringIO()
    call_command("convert_legacy_gaps", *args, stdout=out)
    return out.getvalue()


def test_legacy_dry_run_counts_and_writes_nothing(legacy):
    words, todo, _ = legacy
    output = run()
    assert "Dry run: nothing written. Would convert 3 value(s)." in output
    assert "manual entity_term text: 1" in output
    assert "manual TODO placeholder: 1" in output
    assert "interstitial unresolved (annotation unchanged): 1" in output
    assert not GapFlag.objects.exists()
    words.refresh_from_db()
    assert words.record["entity_term"] == "nitrogen addition"


def test_legacy_conversion_keeps_the_original_and_reverts(legacy, people):
    words, todo, statement = legacy
    output = run("--apply", "--user", "owner")
    assert "Converted 3 value(s)." in output
    flags = GapFlag.objects.filter(origin="legacy")
    assert flags.count() == 3
    from_words = flags.get(original_value="nitrogen addition")
    words.refresh_from_db()
    assert words.record["entity_term"] == from_words.placeholder
    assert from_words.node == Node.objects.get(pk=words.pk)
    assert from_words.sentence == "Nitrogen addition"
    from_todo = flags.get(original_value="TODO:grass_biomass")
    assert from_todo.slot_path == QUALITY and from_todo.phrase == "grass biomass"
    statement.refresh_from_db()
    assert set(statement.validation["gaps"]) == {from_words.key, from_todo.key}
    interstitial = flags.get(workflow="interstitial")
    assert interstitial.phrase == "shrub cover" and interstitial.phrase_start == 16
    assert AuditEvent.objects.filter(action="gap.legacy").count() == 3
    # Running again finds nothing left to convert.
    assert "Would convert 0 value(s)." in run()
    assert "Reverted 3" in run("--revert", "--user", "owner")
    words.refresh_from_db()
    todo.refresh_from_db()
    assert words.record["entity_term"] == "nitrogen addition"
    assert todo.definition["fillers"][0]["value"] == "TODO:grass_biomass"
    assert not GapFlag.objects.exists()


def test_legacy_writes_need_a_user(legacy):
    with pytest.raises(CommandError, match="--user is required"):
        run("--apply")
    with pytest.raises(CommandError, match="No user"):
        run("--revert", "--user", "nobody")
