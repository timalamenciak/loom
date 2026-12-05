"""StatementSet exports and ecoskos: terms as stored with their IRIs and the
release in the header, statements with term gaps left out unless asked for,
and replacements written in place of retired terms on request. WARP's scripts
are stubbed (test_checking.py does the same)."""

from __future__ import annotations

import pytest
import yaml

from apps.annotation import checking, services
from apps.audit.models import AuditEvent
from apps.warp.core import gap_text
from tests.annotation.conftest import span
from tests.ecoskos.conftest import NS
from tests.ecoskos.manual.test_sync import later_release, node

pytestmark = pytest.mark.django_db

POA = "NCBITaxon:9000002"


@pytest.fixture
def two(aset, people, ecoskos_release):
    """A complete statement over a prototype term, and one with a term gap."""
    annie = people["annie"]
    services.select_term(aset, annie, {"id": POA})
    proto = node(aset, annie, "TODO:ecoskos-0000013")
    flag = services.flag_gap(
        aset,
        annie,
        {"target": "template:attribute_of_population.attribute", "phrase": "vigour"},
    )
    gapped = node(aset, annie, flag.placeholder)
    cause = services.create_node(aset, annie, {"name": "nitrogen", "entity_term": POA})
    made = []
    for target in (proto, gapped):
        statement = services.create_statement(
            aset,
            annie,
            "causal",
            {"subject": cause.handle, "predicate": "causes", "object": target.handle},
            [span(aset, annie, "grass biomass").pk],
        )
        services.advance(statement, annie, "complete", as_role="annotator")
        made.append(statement)
    return made


@pytest.fixture
def assembled(monkeypatch):
    """The real assembly, recorded; WARP's scripts say the set is valid."""
    calls = []
    real = checking.assemble

    def record(*args, **kwargs):
        built = real(*args, **kwargs)
        calls.append(
            {"statements": [s.handle for s in args[2]], **kwargs, "built": built}
        )
        return built

    monkeypatch.setattr(checking, "assemble", record)
    monkeypatch.setattr(
        checking.warp_validate,
        "validate",
        lambda *a, **k: {
            "valid": True,
            "errors": 0,
            "warnings": 0,
            "not_run": [],
            "layers": [],
        },
    )
    return calls


def test_gapped_statements_are_left_out_and_counted(aset, people, two, assembled):
    payload, _ = checking.export(aset, people["annie"])
    proto, gapped = two
    assert assembled[-1]["statements"] == [proto.handle]
    text = payload.decode()
    assert text.startswith(
        "# ecoskos 0.5.0: prefix ecoskos: <https://w3id.org/ecoskos/ECOSKOS_>"
    )
    assert f"TODO:ecoskos-0000013 = {NS}0000013 (canopy openness, proposed)" in text
    assert "1 statement(s) with unresolved term gaps left out." in text
    assert "TODO:ecoskos-0000013" in yaml.dump(yaml.safe_load(payload))  # stored as is
    event = AuditEvent.objects.get(action="annotation.export")
    assert (
        event.diff["unresolved_excluded"] == 1
        and event.diff["ecoskos_version"] == "0.5.0"
    )
    assert event.diff["ecoskos_terms"] == {"TODO:ecoskos-0000013": f"{NS}0000013"}
    payload, _ = checking.export(aset, people["annie"], unresolved=True)
    assert assembled[-1]["statements"] == [proto.handle, gapped.handle]
    assert "Includes statements with unresolved term gaps" in payload.decode()


def test_nothing_but_gaps_says_how_to_include_them(aset, people, two, assembled):
    two[0].delete()
    with pytest.raises(checking.ExportError) as refused:
        checking.export(aset, people["annie"])
    assert "?unresolved=1" in refused.value.reasons[0]


def test_replacements_are_written_on_request(aset, people, two, assembled, tmp_path):
    later_release(tmp_path, people["owner"])  # 13 -> 14 -> PATO:0000001
    payload, _ = checking.export(aset, people["annie"])
    assert assembled[-1]["substitute"] == {}
    assert "deprecated" in payload.decode()
    payload, _ = checking.export(aset, people["annie"], replacements=True)
    assert assembled[-1]["substitute"] == {"TODO:ecoskos-0000013": "PATO:0000001"}
    records = yaml.dump(assembled[-1]["built"]["statement_set"])
    assert "PATO:0000001" in records and "TODO:ecoskos-0000013" not in records
    assert "written as PATO:0000001" in payload.decode()
    event = AuditEvent.objects.filter(action="annotation.export").latest("pk")
    assert event.diff["replacements"] == {f"{NS}0000013": "PATO:0000001"}


def test_gap_text_helpers():
    kept = {"TODO:gap-aaaaaaaa": "moss"}
    value = {"a": ["TODO:gap-aaaaaaaa", "TODO:gap-bbbbbbbb"], "b": "x"}
    assert gap_text.open_gaps(value, kept) == {"TODO:gap-bbbbbbbb"}
    assert gap_text.substitute(value, {"x": "y"})["b"] == "y"
    assert gap_text.header(["one"]) == b"# one\n"
