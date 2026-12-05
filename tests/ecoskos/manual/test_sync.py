"""After a new ecoskos release: minted requests are grounded, and prototype
terms the release accepted, deprecated or rejected are reported, replaced
(dry run first) or reopened as gaps, and the replacements undone."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from apps.annotation import services
from apps.audit.models import AuditEvent
from apps.ecoskos import clusters, curation, sync
from apps.ecoskos import services as releases
from apps.ecoskos.models import ClusterAction, GapCluster, GapFlag, ReplacementRun
from tests.annotation.conftest import span
from tests.ecoskos.conftest import CONCEPTS, NS, PATO, concept

pytestmark = pytest.mark.django_db

TEMPLATE = "attribute_of_population"
QUALITY = f"template:{TEMPLATE}.attribute"
POA = "NCBITaxon:9000002"
ISSUE = "https://github.com/eco/ecoskos/issues/42"


def node_data(attribute):
    return {
        "name": "a population",
        "entity_term": POA,
        "definition__template": TEMPLATE,
        "definition__fillers__0__var": "attribute",
        "definition__fillers__0__value": attribute,
        "definition__fillers__1__var": "taxon",
        "definition__fillers__1__value": POA,
    }


def node(aset, user, value):
    services.select_term(aset, user, {"id": value})
    return services.create_node(
        aset, user, node_data(value), [span(aset, user, "grass biomass").pk]
    )


def later_release(tmp_path, user):
    """0.6.0: 11 rejected; 13 deprecated for 14, 14 accepted as PATO_0000001
    (a chain); 20 new, minted from the request's issue."""
    changed = {
        11: concept(11, "garlic mustard performance", "rejected", target="PATO"),
        13: concept(
            13,
            "canopy openness",
            "deprecated",
            replaced=f"{NS}0000014",
            deprecated=True,
        ),
        14: concept(
            14,
            "openness of the canopy",
            "accepted",
            replaced=PATO + "0000001",
            broad=[PATO + "0000001"],
        ),
    }
    items = [changed.get(int(c["id"][-7:]), c) for c in CONCEPTS]
    minted = concept(20, "grass biomass", "proposed", target="PATO")
    minted["linked_issues"] = [ISSUE + "/"]
    path = tmp_path / "loom-0.6.0.json"
    path.write_text(
        json.dumps(
            {
                "scheme": "https://w3id.org/ecoskos",
                "version": "0.6.0",
                "generated": "2026-07-01T00:00:00Z",
                "concepts": [*items, minted],
            }
        )
    )
    return releases.import_release(
        releases.plan_import(str(path)), by=user, activate=True
    )


@pytest.fixture
def in_use(aset, people, ecoskos_release):
    annie = people["annie"]
    services.select_term(aset, annie, {"id": POA})
    deprecated = node(aset, annie, "TODO:ecoskos-0000013")
    rejected = node(aset, annie, "TODO:ecoskos-0000011")
    statement = services.create_statement(
        aset,
        annie,
        "causal",
        {
            "subject": deprecated.handle,
            "predicate": "causes",
            "object": rejected.handle,
        },
        [span(aset, annie, "grass biomass").pk],
    )
    return deprecated, rejected, statement


def attribute(made):
    made.refresh_from_db()
    return {f["var"]: f["value"] for f in made.definition["fillers"]}["attribute"]


def test_the_report_groups_terms_with_their_resolved_replacement(
    project, in_use, people, tmp_path
):
    later_release(tmp_path, people["owner"])
    groups = {g["curie"]: g for g in sync.report(project)}
    assert set(groups) == {"ecoskos:0000011", "ecoskos:0000013"}
    assert groups["ecoskos:0000011"]["status"] == "rejected"
    assert groups["ecoskos:0000011"]["replacement"] is None
    deprecated = groups["ecoskos:0000013"]
    assert deprecated["status"] == "deprecated"
    assert deprecated["replacement"]["id"] == "PATO:0000001"  # 13 -> 14 -> PATO
    assert [u.slot for u in deprecated["uses"]] == [QUALITY]


def test_a_dry_run_writes_nothing(project, in_use, people, tmp_path):
    later_release(tmp_path, people["owner"])
    before = AuditEvent.objects.count()
    plan = sync.apply_replacements(project)
    assert plan["run"] is None
    assert {c["action"] for c in plan["changes"]} == {"replace", "reopen as a gap"}
    deprecated, rejected, _ = in_use
    assert attribute(deprecated) == "TODO:ecoskos-0000013"
    assert attribute(rejected) == "TODO:ecoskos-0000011"
    assert not GapFlag.objects.exists() and not ReplacementRun.objects.exists()
    assert AuditEvent.objects.count() == before
    out = StringIO()
    call_command("ecoskos_sync", stdout=out)
    assert "Dry run: nothing written." in out.getvalue()
    assert (
        "ecoskos:0000013 canopy openness (deprecated): 1 slot(s) -> PATO:0000001"
        in (out.getvalue())
    )
    assert attribute(deprecated) == "TODO:ecoskos-0000013"
    with pytest.raises(CommandError):
        call_command("ecoskos_sync", "--apply")


def test_apply_replaces_reopens_rejected_terms_and_reverts(
    project, in_use, people, tmp_path
):
    curator = people["owner"]
    later_release(tmp_path, curator)
    run = sync.apply_replacements(project, curator, dry_run=False)["run"]
    deprecated, rejected, statement = in_use
    assert attribute(deprecated) == "PATO:0000001"
    flag = GapFlag.objects.get(origin="rejected_term")
    assert attribute(rejected) == flag.placeholder
    assert flag.original_value == "TODO:ecoskos-0000011"
    assert flag.phrase == "garlic mustard performance" and flag.slot_path == QUALITY
    assert flag.node_id == rejected.pk and flag.status == GapFlag.STATUS_OPEN
    replaced = [r for c in run.changes for r in c["replaced"]]
    by_iri = {r["iri"]: r for r in replaced}
    assert by_iri[f"{NS}0000013"]["version"] == "0.5.0"
    assert by_iri[f"{NS}0000013"]["now"] == "PATO:0000001"
    statement.refresh_from_db()
    assert statement.validation["valid"], statement.validation
    assert statement.validation["gaps"] == [flag.key]
    sync.revert(run, curator)
    assert attribute(deprecated) == "TODO:ecoskos-0000013"
    assert attribute(rejected) == "TODO:ecoskos-0000011"
    assert not GapFlag.objects.exists()
    with pytest.raises(curation.Refused):
        sync.revert(run, curator)


def test_the_command_applies_and_reverts(project, in_use, people, tmp_path):
    later_release(tmp_path, people["owner"])
    out = StringIO()
    call_command(
        "ecoskos_sync", "--replacements", "--apply", "--user", "owner", stdout=out
    )
    run = ReplacementRun.objects.get()
    assert f"Applied: replacement run {run.pk}." in out.getvalue()
    call_command("ecoskos_sync", "--revert", str(run.pk), "--user", "owner", stdout=out)
    deprecated, _, _ = in_use
    assert attribute(deprecated) == "TODO:ecoskos-0000013"


@pytest.fixture
def requested(project, aset, people, ecoskos_release):
    annie, curator = people["annie"], people["owner"]
    services.select_term(aset, annie, {"id": POA})
    flag = services.flag_gap(
        aset, annie, {"target": QUALITY, "phrase": "grass biomass"}
    )
    made = services.create_node(
        aset,
        annie,
        node_data(flag.placeholder),
        [span(aset, annie, "grass biomass").pk],
    )
    clusters.recluster(project)
    cluster = GapCluster.objects.get(project=project)
    request = curation.request_term(
        cluster,
        curator,
        label="grass biomass",
        definition="A biomass that grasses make.",
        nearest_upstream="PATO:0000125",
    )
    request.issue_url = ISSUE
    request.save()
    return cluster, made


def test_a_minted_term_grounds_its_requested_cluster(
    project, requested, people, tmp_path
):
    cluster, made = requested
    curator = people["owner"]
    assert sync.resolve_minted(curator) == []  # not in 0.5.0
    later_release(tmp_path, curator)
    (dry,) = sync.resolve_minted(curator, dry_run=True)
    assert dry["concept"].curie == "ecoskos:0000020" and not dry["applied"]
    assert attribute(made).startswith("TODO:gap-")
    (done,) = sync.resolve_minted(curator)
    assert done["applied"] and done["term"]["iri"] == f"{NS}0000020"
    assert attribute(made) == "TODO:ecoskos-0000020"
    cluster.refresh_from_db()
    assert cluster.status == "minted"
    assert set(cluster.flags.values_list("status", flat=True)) == {"minted"}
    chosen = made.annotation_set.selected_terms
    assert any(t.get("iri") == f"{NS}0000020" for t in chosen)
    assert sync.resolve_minted(curator) == []  # done once
    curation.revert(ClusterAction.objects.get(action="mint"), curator)
    cluster.refresh_from_db()
    assert cluster.status == "requested"
    assert attribute(made).startswith("TODO:gap-")


def test_importing_a_release_grounds_minted_terms(project, requested, people, tmp_path):
    cluster, made = requested
    later = tmp_path / "later"
    later.mkdir()
    later_release(later, people["owner"])  # makes the file; import it again below
    GapCluster.objects.filter(pk=cluster.pk).update(status="requested")
    out = StringIO()
    call_command(
        "import_ecoskos",
        "--source",
        str(later / "loom-0.6.0.json"),
        "--activate",
        "--user",
        "owner",
        stdout=out,
    )
    assert "Minted: grass biomass -> ecoskos:0000020" in out.getvalue()
    assert attribute(made) == "TODO:ecoskos-0000020"


def test_the_release_changes_page(client, project, in_use, people, tmp_path):
    from django.urls import reverse

    later_release(tmp_path, people["owner"])
    url = reverse("ecoskos-replacements", args=[project.pk])
    client.force_login(people["annie"])
    assert client.get(url).status_code == 403
    client.force_login(people["owner"])
    page = client.get(url, {"preview": "1"}).content.decode()
    assert "Use <strong>PATO:0000001</strong>" in page and "Apply replacements" in page
    client.post(url)
    run = ReplacementRun.objects.get()
    client.post(url, {"revert": run.pk})
    run.refresh_from_db()
    assert run.reverted_at is not None
