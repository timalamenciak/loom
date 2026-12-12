"""The contract a WARP release must meet for Loom to annotate it.

Parametrised over every predicate group of the installed release, so a group
added in WARP is checked with no test written for it: its statement class
gets a form, a minimal record binds back to itself, and the binder refuses
what the release does not allow.
"""

from __future__ import annotations

import pytest

from apps.warp.core import binding, contract, formspec, synth

HANDLES = contract.HANDLES


def group_names():
    from apps.warp.core import warp_adapter, warp_snapshot

    try:
        schema = warp_adapter.open_schema(warp_snapshot.load())
    except warp_snapshot.SnapshotError:
        return ["(no snapshot)"]
    return [g.name for g in schema.groups]


def classes_of(schema):
    """Every class a manual annotation fills in through a form."""
    from apps.warp.core import policy

    names = [g.statement_class for g in schema.groups]
    names += [c.class_name for c in schema.supporting]
    names += [policy.NODE_CLASS, policy.DOCUMENT_CLASS, policy.AGENT_CLASS]
    return list(dict.fromkeys(names))


@pytest.fixture(params=group_names())
def group(request, warp_schema):
    if request.param == "(no snapshot)":
        pytest.skip("WARP snapshot unavailable")
    return warp_schema.group(request.param)


def test_every_authorable_slot_has_a_widget(warp_schema):
    for class_name in classes_of(warp_schema):
        fields = formspec.form_spec(warp_schema, class_name)
        for spec in formspec.walk(fields):
            assert spec.widget in formspec.WIDGETS, (class_name, spec.path)
            if spec.widget in ("select", "autocomplete"):
                assert spec.choices, (class_name, spec.path)
            if spec.widget == "fieldset":
                assert spec.fields or not spec.required, (class_name, spec.path)


def test_a_statement_form_shows_only_authored_slots(warp_schema, group):
    from apps.warp.core import policy

    names = {f.name for f in formspec.form_spec(warp_schema, group.statement_class)}
    assert {"subject", "predicate"} <= names
    assert not names & set(policy.TOOL_FILLED)


def test_a_minimal_statement_binds_back_to_itself(warp_schema, group):
    record = synth.minimal_record(warp_schema, group.statement_class, HANDLES)
    posted = binding.flatten(warp_schema, group.statement_class, record)
    bound = binding.bind(warp_schema, group.statement_class, posted, handles=HANDLES)
    assert bound.errors == {}
    assert bound.record == record


@pytest.mark.parametrize("name", ["CausalNode", "EcoDocument", "EcoAgent"])
def test_frame_records_bind_back(warp_schema, name):
    record = synth.minimal_record(warp_schema, name, HANDLES)
    posted = binding.flatten(warp_schema, name, record)
    assert binding.bind(warp_schema, name, posted, handles=HANDLES).record == record


def test_supporting_records_bind_back(warp_schema):
    handles = contract.handles_for(warp_schema)
    for collection in warp_schema.supporting:
        record = synth.minimal_record(warp_schema, collection.class_name, handles)
        posted = binding.flatten(warp_schema, collection.class_name, record)
        bound = binding.bind(
            warp_schema, collection.class_name, posted, handles=handles
        )
        assert bound.errors == {}, collection.name
        assert bound.record == record, collection.name


def test_binding_refuses_what_the_release_does_not_allow(warp_schema, group):
    posted = binding.flatten(
        warp_schema,
        group.statement_class,
        synth.minimal_record(warp_schema, group.statement_class, HANDLES),
    )
    posted["predicate"] = "not_a_predicate"
    posted["subject"] = "node:unknown"
    posted.pop("object", None)
    bound = binding.bind(warp_schema, group.statement_class, posted, handles=HANDLES)
    assert "not one of the allowed values" in bound.errors["predicate"]
    assert "not a known node" in bound.errors["subject"]
    assert bound.errors["object"] == "is required"


def _first(fields, widget, **attrs):
    for spec in formspec.walk(fields):
        if spec.widget == widget and all(
            getattr(spec, k) == v for k, v in attrs.items()
        ):
            return spec
    return None


def test_a_term_must_use_an_allowed_prefix(warp_schema):
    from apps.warp.core import policy

    owner, name = policy.SLOT_TARGETS["place"]
    spec = formspec.field_for(warp_schema, warp_schema.slot(owner, name), name, 0)
    assert spec.widget == "term" and spec.multivalued
    ok = binding.bind(warp_schema, owner, {"place__0": "wd:Q1"})
    assert ok.record.get("place") == ["wd:Q1"]
    bad = binding.bind(warp_schema, owner, {"place__0": "NCBITaxon:9606"})
    assert "is not allowed here" in bad.errors["place[0]"]


def test_a_reference_may_also_be_a_listed_value(warp_schema):
    for class_name in classes_of(warp_schema):
        spec = _first(formspec.form_spec(warp_schema, class_name), "node_or_value")
        if spec is None:
            continue
        value = spec.choices[0][0]
        bound = binding.bind(
            warp_schema, class_name, {binding.key_of(spec.path): value}, handles=HANDLES
        )
        assert spec.path not in bound.errors
        return
    pytest.skip("this release has no slot that is a node or a listed value")


def test_multivalued_items_keep_their_order_and_skip_blanks(warp_schema):
    from apps.warp.core import policy

    owner, name = policy.SLOT_TARGETS["place"]
    bound = binding.bind(
        warp_schema, owner, {"place__2": "wd:Q2", "place__0": "wd:Q1", "place__1": ""}
    )
    assert bound.record["place"] == ["wd:Q1", "wd:Q2"]


def test_numbers_are_coerced_and_bad_ones_named():
    spec = formspec.Field("value", "value", "Value", "number", True, False)
    assert binding._coerce(spec, "3", None) == 3
    assert binding._coerce(spec, "2.5", None) == 2.5
    with pytest.raises(ValueError, match="must be a number"):
        binding._coerce(spec, "two", None)


def test_labels_read_as_words():
    assert formspec.label("statementText") == "Statement text"
    assert formspec.label("causal_language") == "Causal language"
    assert (
        formspec.label("directionOfEvidenceProvided")
        == "Direction of evidence provided"
    )


# --- a hand annotation of every group meets the contract ---------------------------


def test_a_statement_form_asks_judgements_only_of_verdicts(warp_schema, group):
    from apps.warp.core import policy

    names = {f.name for f in formspec.statement_form(warp_schema, group)}
    if group.verdict_required:
        assert policy.VERDICT_SLOT in names
    else:
        assert not names & set(policy.JUDGEMENT_SLOTS)


def test_a_minimal_hand_annotation_meets_the_contract(warp_schema, group):
    report = contract.check_group(warp_schema, group)
    assert report["breaches"] == []
    fragment = contract.manual_fragment(
        warp_schema, contract.minimal_annotation(warp_schema, group)
    )
    (made,) = fragment["records"][group.statements_slot]
    assert made["source_spans"][0]["start_char"] == 10
    assert made["recordMetadata"]["contributions"][0]["contributor"] == "@annotator"


@pytest.mark.slow
def test_a_minimal_hand_annotation_passes_warps_own_checks(warp_schema, group):
    """Assembled, derived and checked by WARP's scripts, then rendered."""
    report = contract.check_group(warp_schema, group, scripts=True)
    assert report["breaches"] == []


def test_a_handle_in_use_is_refused(warp_schema, group):
    from apps.warp.core import warp_fragment

    annotation = contract.minimal_annotation(warp_schema, group)
    statement = {**annotation["statement"], "handle": "node:h1"}
    fragment = warp_fragment.build_manual_fragment(
        warp_schema,
        warp_fragment.source_records(contract.SOURCE_STATE),
        statements=[statement],
        nodes=annotation["nodes"],
        created=contract.CREATED,
    )
    assert [r["reason"] for r in fragment["refused"]] == [
        "handle node:h1 is already in use"
    ]


def test_a_required_alternative_is_enforced(warp_schema):
    """A class that needs one of several slots says so when none is given."""
    for class_name in classes_of(warp_schema):
        for spec in formspec.walk(formspec.form_spec(warp_schema, class_name)):
            if spec.widget == "fieldset" and spec.alternatives:
                _, slots = spec.alternatives[0]
                bound = binding.bind(warp_schema, spec.range, {}, handles=HANDLES)
                assert bound.errors["*"] == f"needs one of {', '.join(slots)}"
                given = synth.minimal_record(warp_schema, spec.range, HANDLES)
                posted = binding.flatten(warp_schema, spec.range, given)
                assert "*" not in binding.bind(warp_schema, spec.range, posted).errors
                return
    pytest.skip("this release has no class that needs one of several slots")


def test_a_pattern_is_enforced():
    spec = formspec.Field(
        "currency", "currency", "Currency", "text", True, False, pattern="^[A-Z]{3}$"
    )
    record = binding._bind_fields([spec], {"currency": "dollars"}, "", None, {}, "")
    errors = {}
    binding._bind_fields([spec], {"currency": "dollars"}, "", None, errors, "")
    assert record == {} and "expected form" in errors["currency"]


def test_a_minimal_annotation_round_trips_through_a_workbook(warp_schema, group):
    """Contract, step 4: what a group's form binds survives a workbook, and
    binds back from it, with no code naming the group."""
    from apps.warp.core import excel

    made = contract.minimal_annotation(warp_schema, group)
    record = made["statement"]["record"]
    data = {
        "nodes": [
            {
                "handle": n["id"],
                "passages": [],
                "record": {k: v for k, v in n.items() if k != "id"},
            }
            for n in made["nodes"]
        ],
        "collections": {
            name: [
                {"handle": r["id"], "record": {k: v for k, v in r.items() if k != "id"}}
                for r in records
            ]
            for name, records in made["supporting"].items()
        },
        "groups": {
            group.name: [
                {
                    "handle": "@s1",
                    "status": "draft",
                    "passages": ["A sentence."],
                    "record": record,
                }
            ]
        },
    }
    content = excel.write(warp_schema, data, {})
    found = excel.read(warp_schema, content)
    assert not found.problems
    (statement,) = [i for i in found.items if i.kind == "group"]
    assert statement.passages == ["A sentence."] and not statement.problems
    fields = formspec.statement_form(warp_schema, group)
    rebound = binding.bind(
        warp_schema,
        group.statement_class,
        binding.flatten(warp_schema, group.statement_class, statement.record, fields),
        handles=HANDLES,
        fields=fields,
    )
    assert not rebound.errors, rebound.errors
    assert rebound.record == record
    nodes = [i for i in found.items if i.kind == "nodes"]
    assert [n.handle for n in nodes] == [n["id"] for n in made["nodes"]]


def test_approval_runs_the_contract(warp_release, monkeypatch):
    from apps.warp.core import warp_snapshot

    assert warp_snapshot.schema_problems(warp_release) == []
    breached = {"groups": [{"group": "g", "breaches": ["no form"], "notes": []}]}
    monkeypatch.setattr(contract, "check", lambda schema, **kw: breached)
    assert warp_snapshot.schema_problems(warp_release) == ["contract, g: no form"]
