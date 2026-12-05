"""Prototype terms as `ecoskos:` CURIEs, where the WARP release declares the
prefix and the slot takes it: the picker offers them so, and a logged,
reversible run rewrites the placeholders stored before; slots and releases
that cannot hold a CURIE keep the placeholder, with the reason. Exports say
whether the release declares the prefix."""

from __future__ import annotations

from io import StringIO

import pytest
import yaml
from django.core.management import call_command

from apps.annotation import services
from apps.annotation.models import Statement
from apps.audit.models import AuditEvent
from apps.ecoskos import curation, picker, sync
from apps.ecoskos.models import ReplacementRun
from apps.warp import terms
from apps.warp.core import warp_identifiers
from tests.annotation.conftest import span
from tests.ecoskos.conftest import NS
from tests.ecoskos.manual.test_export import assembled  # noqa: F401  (fixture)
from tests.ecoskos.manual.test_sync import POA, QUALITY, attribute, node

pytestmark = pytest.mark.django_db

# The release before WARP declared ecoskos: (still approved: projects and
# annotations pinned to it keep their placeholders).
BEFORE_ECOSKOS = "130d694d9247c6bc7679411303f5933f1572160c"


@pytest.fixture
def stored(aset, people, ecoskos_release):
    """A complete statement whose object holds a placeholder stored before
    the release declared ecoskos:."""
    annie = people["annie"]
    services.select_term(aset, annie, {"id": POA})
    proto = node(aset, annie, "TODO:ecoskos-0000013")
    cause = services.create_node(aset, annie, {"name": "nitrogen", "entity_term": POA})
    statement = services.create_statement(
        aset,
        annie,
        "causal",
        {"subject": cause.handle, "predicate": "causes", "object": proto.handle},
        [span(aset, annie, "grass biomass").pk],
    )
    services.advance(statement, annie, "complete", as_role="annotator")
    return proto, statement


def test_the_picker_offers_a_curie_only_where_the_slot_takes_it(aset, ecoskos_release):
    schema = services.schema_of(aset)
    prefixes = warp_identifiers.PrefixMap(schema)
    quality = terms.target(schema, QUALITY)
    taxon = terms.target(schema, "template:attribute_of_population.taxon")
    assert picker.takes_curie(quality, prefixes)
    assert not picker.takes_curie(taxon, prefixes)  # taxa are NCBITaxon only
    (found,) = [
        c for c in picker.search("canopy openness", quality, prefixes) if c["exact"]
    ]
    assert found["id"] == "ecoskos:0000013"
    assert picker.slot_value("ecoskos:0000013", taxon, prefixes) == (
        "TODO:ecoskos-0000013"
    )


def test_a_chosen_curie_is_recorded_and_passes_the_check(aset, people, ecoskos_release):
    annie = people["annie"]
    services.select_term(aset, annie, {"id": POA})
    made = node(aset, annie, "ecoskos:0000013")
    aset.refresh_from_db()
    chosen = [t for t in aset.selected_terms if t.get("ecoskos_id")]
    assert chosen == [
        {
            "id": "ecoskos:0000013",
            "label": "canopy openness",
            "source": "ecoskos",
            "ecoskos_id": "ecoskos:0000013",
            "iri": f"{NS}0000013",
            "ecoskos_version": "0.5.0",
        }
    ]
    assert attribute(made) == "ecoskos:0000013"
    with pytest.raises(LookupError):
        picker.selection("ecoskos:0000013", "ecoskos:0000011")


def test_a_dry_run_plans_and_writes_nothing(project, stored, people):
    before = AuditEvent.objects.count()
    found = sync.rewrite_curies(project)
    assert found["run"] is None
    (change,) = found["changes"]
    assert change["action"] == "rewrite" and change["slot"] == QUALITY
    assert change["curie"] == "ecoskos:0000013" and change["version"] == "0.5.0"
    assert attribute(stored[0]) == "TODO:ecoskos-0000013"
    assert AuditEvent.objects.count() == before


def test_apply_rewrites_keeps_status_and_reverts(project, stored, people):
    curator = people["owner"]
    proto, statement = stored
    run = sync.rewrite_curies(project, curator, dry_run=False)["run"]
    assert run.kind == "curies"
    assert attribute(proto) == "ecoskos:0000013"
    statement.refresh_from_db()
    assert statement.status == Statement.STATUS_COMPLETE  # notation only
    assert statement.validation["valid"], statement.validation
    assert statement.validation["prototype_terms"][0]["ecoskos_version"] == "0.5.0"
    (rewritten,) = run.changes[0]["rewritten"]
    assert rewritten == {
        "slot": QUALITY,
        "from": "TODO:ecoskos-0000013",
        "to": "ecoskos:0000013",
        "iri": f"{NS}0000013",
        "version": "0.5.0",
    }
    event = AuditEvent.objects.get(action="ecoskos.curies.apply")
    assert event.diff["terms"] == [f"{NS}0000013"]
    assert AuditEvent.objects.filter(action="annotation.node.renotate").exists()
    assert sync.rewrite_curies(project)["changes"] == []  # nothing left
    sync.revert(run, curator)
    assert attribute(proto) == "TODO:ecoskos-0000013"
    statement.refresh_from_db()
    assert statement.status == Statement.STATUS_COMPLETE
    assert AuditEvent.objects.filter(action="ecoskos.curies.revert").exists()
    with pytest.raises(curation.Refused):
        sync.revert(run, curator)


def test_a_slot_changed_since_is_not_reverted(project, stored, people):
    curator = people["owner"]
    proto, _ = stored
    run = sync.rewrite_curies(project, curator, dry_run=False)["run"]
    services.select_term(proto.annotation_set, people["annie"], {"id": POA})
    proto.refresh_from_db()
    services.renotate(
        proto,
        people["annie"],
        record={**proto.record, "name": "renamed"},
        definition=proto.definition,
    )
    with pytest.raises(curation.Refused):
        sync.revert(run, curator)
    assert attribute(proto) == "ecoskos:0000013"


def test_a_release_without_the_prefix_keeps_placeholders(
    aset, project, people, ecoskos_release
):
    type(aset).objects.filter(pk=aset.pk).update(warp_commit=BEFORE_ECOSKOS)
    aset.refresh_from_db()
    annie = people["annie"]
    services.select_term(aset, annie, {"id": POA})
    node(aset, annie, "TODO:ecoskos-0000013")
    (change,) = sync.rewrite_curies(project)["changes"]
    assert change["action"] == "keep"
    assert "does not declare ecoskos:" in change["reason"]
    assert sync.rewrite_curies(project, people["owner"], dry_run=False)["run"] is None


def test_the_command_reports_applies_and_reverts(project, stored, people):
    out = StringIO()
    call_command("ecoskos_sync", "--curies", stdout=out)
    assert "Dry run: nothing written." in out.getvalue()
    assert "TODO:ecoskos-0000013: would write ecoskos:0000013" in out.getvalue()
    assert attribute(stored[0]) == "TODO:ecoskos-0000013"
    call_command("ecoskos_sync", "--curies", "--apply", "--user", "owner", stdout=out)
    run = ReplacementRun.objects.get(kind="curies")
    assert f"Applied: CURIE run {run.pk}." in out.getvalue()
    assert attribute(stored[0]) == "ecoskos:0000013"
    call_command("ecoskos_sync", "--revert", str(run.pk), "--user", "owner", stdout=out)
    assert attribute(stored[0]) == "TODO:ecoskos-0000013"


def test_an_export_writes_curies_and_says_the_prefix_is_declared(
    aset, project, stored, people, assembled  # noqa: F811  (fixture)
):
    sync.rewrite_curies(project, people["owner"], dry_run=False)
    payload, _ = checking_export(aset, people["annie"])
    text = payload.decode()
    assert text.startswith(
        "# ecoskos 0.5.0: prefix ecoskos: <https://w3id.org/ecoskos/ECOSKOS_> "
        "(declared by this WARP release)"
    )
    assert f"ecoskos:0000013 = {NS}0000013 (canopy openness, proposed)" in text
    assert "ecoskos:0000013" in yaml.dump(yaml.safe_load(payload))
    event = AuditEvent.objects.get(action="annotation.export")
    assert event.diff["ecoskos_prefix_declared"] is True
    assert event.diff["ecoskos_prefix"] == f"ecoskos: {NS}"


def checking_export(aset, user):
    from apps.annotation import checking

    return checking.export(aset, user)
