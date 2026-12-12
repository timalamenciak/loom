"""The manual WARP workflow's services: binding, checks, status and audit."""

from __future__ import annotations

import pytest

from apps.annotation import fragments, services
from apps.annotation.models import Statement
from apps.audit.models import AuditEvent
from apps.warp.core import binding
from tests.annotation.conftest import assign, span

pytestmark = pytest.mark.django_db


def node(aset, user, name, term="TODO:x"):
    return services.create_node(aset, user, {"name": name, "entity_term": term})


def causal(aset, user, subject, obj, phrase, **extra):
    data = {
        "subject": subject.handle,
        "predicate": "causes",
        "object": obj.handle,
        **extra,
    }
    return services.create_statement(
        aset, user, "causal", data, [span(aset, user, phrase).pk]
    )


@pytest.fixture
def pair(aset, people):
    user = people["annie"]
    return (
        node(aset, user, "nitrogen addition"),
        node(aset, user, "grass biomass"),
    )


def test_opening_needs_the_documents_text(project, people):
    from apps.annotation.services import NotReady, open_set
    from apps.projects.models import Document

    bare = Document.objects.create(project=project, source="manual", title="No text")
    with pytest.raises(NotReady):
        open_set(assign(project, bare, people, "annie"), people["annie"])


def test_opening_pins_the_release_and_starts_the_work(aset, assignment, project):
    from apps.warp import pins

    assignment.refresh_from_db()
    assert aset.warp_commit == pins.commit_for(project)
    assert aset.document_text.conversion == "abstract"
    assert assignment.status == "in_progress"
    assert AuditEvent.objects.filter(action="annotation.set.open").exists()


def test_a_statement_is_bound_checked_and_audited(aset, people, pair):
    statement = causal(aset, people["annie"], *pair, "Nitrogen addition increased")
    assert statement.handle.startswith("@s") and statement.predicate == "causes"
    assert statement.status == Statement.STATUS_DRAFT
    assert statement.validation["valid"], statement.validation
    assert statement.validation["linkml_valid"] is not False
    assert AuditEvent.objects.filter(
        action="annotation.statement.create", target_id=str(statement.pk)
    ).exists()


def test_the_form_refuses_what_warp_does_not_allow(aset, people, pair):
    with pytest.raises(services.Invalid) as raised:
        services.create_statement(
            aset,
            people["annie"],
            "causal",
            {"subject": "node:h99", "predicate": "nope", "object": pair[1].handle},
            [span(aset, people["annie"], "Grazing").pk],
        )
    assert set(raised.value.errors) == {"subject", "predicate"}
    with pytest.raises(services.Invalid, match="no group"):
        services.create_statement(aset, people["annie"], "folklore", {}, [])


def test_a_statement_needs_its_text(aset, people, pair):
    with pytest.raises(services.Invalid, match="select the text"):
        services.create_statement(
            aset,
            people["annie"],
            "causal",
            {
                "subject": pair[0].handle,
                "predicate": "causes",
                "object": pair[1].handle,
            },
            [],
        )


def test_judgements_are_not_asked_of_a_source_statement(aset, people, pair):
    statement = causal(
        aset, people["annie"], *pair, "Nitrogen addition", direction="supports"
    )
    assert "direction" not in statement.record


def test_status_moves_only_by_the_right_person(aset, people, pair):
    statement = causal(aset, people["annie"], *pair, "Nitrogen addition increased")
    with pytest.raises(services.Invalid, match="cannot become reviewed"):
        services.advance(statement, people["rita"], "reviewed", as_role="reviewer")
    services.advance(statement, people["annie"], "complete", as_role="annotator")
    with pytest.raises(services.Invalid, match="only a reviewer"):
        services.advance(statement, people["annie"], "reviewed", as_role="annotator")
    services.advance(statement, people["rita"], "reviewed", as_role="reviewer")
    services.advance(statement, people["rita"], "gold", as_role="reviewer")
    statement.refresh_from_db()
    assert statement.status == "gold" and statement.adjudicated_by == people["rita"]
    moves = AuditEvent.objects.filter(action="annotation.statement.status")
    assert [e.diff["to"] for e in moves.order_by("pk")] == [
        "complete",
        "reviewed",
        "gold",
    ]


def test_a_failing_check_cannot_be_marked_complete(aset, people, pair, monkeypatch):
    statement = causal(aset, people["annie"], *pair, "Nitrogen addition increased")
    statement.validation = {**statement.validation, "valid": False}
    statement.save()
    monkeypatch.setattr(services, "check_is_current", lambda s, schema=None: True)
    with pytest.raises(services.Invalid, match="does not pass"):
        services.advance(statement, people["annie"], "complete", as_role="annotator")


def test_editing_a_complete_statement_makes_it_a_draft(aset, people, pair):
    statement = causal(aset, people["annie"], *pair, "Nitrogen addition increased")
    services.advance(statement, people["annie"], "complete", as_role="annotator")
    posted = binding.flatten(
        services.schema_of(aset), "CausalStatement", statement.record
    )
    services.update_statement(statement, people["annie"], {**posted, "negated": "on"})
    statement.refresh_from_db()
    assert statement.status == "draft" and statement.record["negated"] is True


def test_editing_a_node_reopens_the_statements_that_use_it(aset, people, pair):
    statement = causal(aset, people["annie"], *pair, "Nitrogen addition increased")
    services.advance(statement, people["annie"], "complete", as_role="annotator")
    services.update_node(
        pair[0], people["annie"], {"name": "N fertiliser", "entity_term": "TODO:n"}
    )
    statement.refresh_from_db()
    assert statement.status == "draft"


def test_what_is_referred_to_cannot_be_deleted(aset, people, pair):
    causal(aset, people["annie"], *pair, "Nitrogen addition increased")
    with pytest.raises(services.Invalid, match="refers to this node"):
        services.delete_node(pair[0], people["annie"])


def test_a_node_from_a_template_keeps_its_definition(aset, people):
    from apps.warp.core import warp_identifiers

    schema = services.schema_of(aset)
    templates = warp_identifiers.node_templates(schema)
    template_id, template = next(iter(templates.items()))
    var = template["vars"][0]["name"]
    made = services.create_node(
        aset,
        people["annie"],
        {
            "name": "grass population",
            "entity_term": "TODO:grass",
            "definition__template": template_id,
            "definition__fillers__0__var": var,
            "definition__fillers__0__value": "TODO:grass",
        },
    )
    assert made.template == template_id
    assert made.definition["fillers"] == [{"var": var, "value": "TODO:grass"}]
    with pytest.raises(services.Invalid, match="not a node template"):
        services.create_node(
            aset,
            people["annie"],
            {"name": "x", "entity_term": "TODO:x", "definition__template": "nope"},
        )
    assert services.template_name(template, {var: "Poa"}).count("Poa") >= (
        1 if "{" in template.get("name", "") else 0
    )


def test_two_annotators_of_one_paper_mint_different_statement_ids(
    project, document, people
):
    from apps.warp.core import warp_assemble

    made = {}
    for name in ("annie", "bert"):
        user = people[name]
        aset = services.open_set(assign(project, document, people, name), user)
        a, b = node(aset, user, "nitrogen addition"), node(aset, user, "grass biomass")
        causal(aset, user, a, b, "Nitrogen addition increased")
        schema = services.schema_of(aset)
        assembled = warp_assemble.Assembler(
            schema,
            fragments.source_state(aset),
            annotation=fragments.annotation_key(aset),
        ).assemble({"m": fragments.build(aset, schema)}, person=fragments.person(aset))
        (statement,) = assembled["statement_set"]["causal_statements"]
        made[name] = statement["id"]
    assert made["annie"] != made["bert"]
    assert all("doi-10.9999-grass" in i for i in made.values())


def test_every_group_can_be_annotated_by_hand(aset, people):
    """Through the services, with each group's minimal statement and the
    supporting records it needs: no group is named in the manual workflow."""
    from apps.warp.core import formspec, synth

    user = people["annie"]
    schema = services.schema_of(aset)
    node(aset, user, "one")
    node(aset, user, "two")
    # Create supporting records in dependency order (some records reference
    # others, e.g. StudyAppraisal references EcoStudy and AppraisalScheme).
    pending = [c for c in schema.supporting if not c.node_keyed]
    while pending:
        made_any = False
        remaining = []
        for collection in pending:
            try:
                record = synth.minimal_record(
                    schema, collection.class_name, services.handles(aset, schema)
                )
            except LookupError:
                remaining.append(collection)
                continue
            posted = binding.flatten(schema, collection.class_name, record)
            services.create_record(aset, user, collection.name, posted)
            made_any = True
        assert made_any, [c.name for c in remaining]
        pending = remaining
    for group in schema.groups:
        fields = formspec.statement_form(schema, group)
        record = synth.minimal_record(
            schema, group.statement_class, services.handles(aset, schema)
        )
        posted = binding.flatten(schema, group.statement_class, record, fields)
        statement = services.create_statement(
            aset, user, group.name, posted, [span(aset, user, "Grazing").pk]
        )
        assert statement.validation["valid"], (group.name, statement.validation)
