"""How WARP's whole-set results are read back onto an annotation, and how an
export is refused or written, with WARP's scripts stubbed (the slow tests in
test_review.py run them for real)."""

from __future__ import annotations

import pytest
import yaml

from apps.annotation import checking, services
from apps.annotation.models import AnnotationSet
from apps.audit.models import AuditEvent
from tests.annotation.conftest import span

pytestmark = pytest.mark.django_db

STATEMENT_SET = {"id": "warp:set/1", "statements": []}


def sid(statement):
    """The WARP identifier assembly gives the statement (its manual unit)."""
    return f"warp:statement/paper/assignment-1/m-{statement.handle[1:]}"


@pytest.fixture
def statement(aset, people):
    make = services.create_node
    a = make(
        aset, people["annie"], {"name": "nitrogen addition", "entity_term": "TODO:n"}
    )
    b = make(aset, people["annie"], {"name": "grass biomass", "entity_term": "TODO:g"})
    made = services.create_statement(
        aset,
        people["annie"],
        "causal",
        {"subject": a.handle, "predicate": "causes", "object": b.handle},
        [span(aset, people["annie"], "Nitrogen addition increased").pk],
    )
    assert made.validation["valid"]
    return made


@pytest.fixture
def warp(monkeypatch, statement):
    """Stand-ins for assembly and WARP's scripts; `result` is what they say."""
    SID = sid(statement)
    result = {
        "valid": False,
        "errors": 1,
        "warnings": 1,
        "not_run": [],
        "layers": [
            {
                "layer": "scripts",
                "check": "check_values",
                "messages": [
                    {"severity": "error", "message": "bad value", "statement_id": SID},
                    {"severity": "warning", "message": "about the set"},
                ],
            }
        ],
    }
    built = {
        "statement_set": STATEMENT_SET,
        "statement_findings": {},
        "identity_rule": "warp-tool-identity/2",
        "ungrouped": [{"statement": SID, "reason": "no proposition"}],
    }
    monkeypatch.setattr(checking, "assemble", lambda *a, **k: built)
    monkeypatch.setattr(checking.warp_validate, "validate", lambda *a, **k: result)
    monkeypatch.setattr(
        checking.warp_validate,
        "render",
        lambda *a, **k: {
            "statements": {
                SID: {
                    "sentence": "Nitrogen addition causes biomass.",
                    "missing": ["scope"],
                }
            },
            "rule": "warp-rosetta/2",
        },
    )
    return result


def test_messages_are_filed_by_statement_and_each_keeps_its_rendering(
    aset, statement, warp
):
    checking.request(aset)
    checking.run(checking.claim())
    aset.refresh_from_db()
    result = aset.check_result
    assert aset.check_status == AnnotationSet.CHECK_DONE and result["valid"] is False
    assert [m["message"] for m in result["by_statement"][statement.handle]] == [
        "bad value",
        "no proposition",
    ]
    assert [m["message"] for m in result["general"]] == ["about the set"]
    statement.refresh_from_db()
    assert statement.rendering["text"] == "Nitrogen addition causes biomass."
    assert statement.rendering["missing"] == ["scope"]
    assert checking.rendering_is_current(statement) and checking.is_current(aset)


def test_a_renderer_failure_is_a_warning_not_a_failed_check(
    aset, statement, warp, monkeypatch
):
    def broken(*a, **k):
        raise RuntimeError("renderer gone")

    monkeypatch.setattr(checking.warp_validate, "render", broken)
    result = checking.check(aset)
    assert any("could not render" in m["message"] for m in result["general"])


def test_nothing_passing_is_not_checked(aset):
    result = checking.check(aset)
    assert result["error"] == "no statement passes its own check yet"


def test_an_export_is_refused_with_every_reason(aset, people, statement, warp):
    services.advance(statement, people["annie"], "complete", as_role="annotator")
    with pytest.raises(checking.ExportError) as refused:
        checking.export(aset, people["annie"])
    assert refused.value.reasons == ["check_values: bad value"]


def test_an_export_writes_what_was_checked_and_audits_it(aset, people, statement, warp):
    warp.update(valid=True, errors=0, layers=[])
    services.advance(statement, people["annie"], "complete", as_role="annotator")
    payload, name = checking.export(aset, people["annie"])
    assert yaml.safe_load(payload) == STATEMENT_SET
    assert name.endswith(".warp.statements.yaml") and ".gold." not in name
    event = AuditEvent.objects.get(action="annotation.export")
    assert event.diff["identity_rule"] == "warp-tool-identity/2"
    assert event.diff["exporter"] == checking.EXPORTER_VERSION
    with pytest.raises(checking.ExportError, match="Nothing"):
        checking.export(aset, people["annie"], gold_only=True)
