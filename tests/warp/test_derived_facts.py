"""What Loom reads from a WARP release instead of naming it in code.

The golden tests pin each derived fact, on the release Loom was built
against (130d694, WARP 0.7.0), to the constant it replaced: deriving them
changed nothing. The plan tests cover where the script order comes from.
"""

from __future__ import annotations

from functools import cached_property

import pytest

from apps.warp.core import hints, policy, warp_adapter

GOLDEN_COMMIT = "130d694d9247c6bc7679411303f5933f1572160c"


@pytest.fixture
def golden(warp_schema):
    """The golden release, approved still, whatever the default is now."""
    if warp_schema.snapshot.commit == GOLDEN_COMMIT:
        return warp_schema
    from apps.warp.core import warp_snapshot

    try:
        return warp_adapter.open_schema(warp_snapshot.load(commit=GOLDEN_COMMIT))
    except warp_snapshot.SnapshotError:
        pytest.skip("golden values are for WARP 0.7.0 @ 130d694 (not acquired)")


def fresh(schema):
    """The same snapshot with its cached facts forgotten."""
    clone = warp_adapter.WarpSchema.__new__(warp_adapter.WarpSchema)
    clone.__dict__.update(
        {
            k: v
            for k, v in schema.__dict__.items()
            if not isinstance(getattr(type(schema), k, None), cached_property)
        }
    )
    return clone


# --- the frame Loom names exists ---------------------------------------------------


def test_every_frame_name_exists(warp_schema):
    classes = set(warp_schema.sv.all_classes())
    slots = set(warp_schema.sv.all_slots())
    for name in (
        policy.NODE_CLASS,
        policy.NODE_DEFINITION_CLASS,
        policy.DOCUMENT_CLASS,
        policy.AGENT_CLASS,
        policy.STATEMENT_CLASS,
        policy.PROPOSITION_CLASS,
    ):
        assert name in classes, name
    for name in policy.NODE_DEFINITION_OWN:
        assert warp_schema.slot(policy.NODE_DEFINITION_CLASS, name) is not None, name
    for name in (*policy.JUDGEMENT_SLOTS, policy.VERDICT_SLOT):
        assert warp_schema.slot(policy.STATEMENT_CLASS, name) is not None, name
    for owner, name in policy.SLOT_TARGETS.values():
        slot = warp_schema.slot(owner, name)
        assert slot is not None and slot.allowed_prefixes, (owner, name)
    # camo_edge_id is gone from WARP; filled by the tool wherever it still appears.
    assert set(policy.TOOL_FILLED) - {"camo_edge_id"} <= slots
    assert (
        (warp_schema.snapshot.root / "scripts")
        .joinpath(f"{policy.PROPOSITION_DERIVATION}.py")
        .is_file()
    )


# --- golden: derived facts equal the constants they replaced ----------------------


def test_supporting_collections(golden):
    assert {c.name: c.class_name for c in golden.supporting} == {
        "study_results": "EcoStudyResult",
        "site_definitions": "SiteDefinition",
        "strategy_definitions": "StrategyDefinition",
        "criteria_sets": "CriteriaSet",
        "agents": "EcoAgent",
    }
    assert {c.name for c in golden.collections if c.node_keyed} == {
        "node_definitions",
        "site_definitions",
        "strategy_definitions",
    }
    assert {c.name for c in golden.collections} - {
        c.name for c in golden.supporting
    } == {"nodes", "node_definitions", "documents"}


def test_link_slots(golden):
    assert golden.link_slots == {
        "justified_by": "proposition",
        "explained_by": "proposition",
        "outcome_reported": "statement",
    }


def test_only_criteria_statements_are_verdicts(golden):
    assert [g.name for g in golden.groups if g.verdict_required] == ["criteria"]


def test_derivation_and_checks(golden):
    assert golden.derivation_plan.scripts == (
        "derive_strategies",
        "derive_projects",
        "derive_propositions",
    )
    assert [golden.takes_names(s) for s in golden.derivation_plan.scripts] == [
        False,
        True,
        True,
    ]
    assert golden.check_plan == (
        ("semantic", "check_statements"),
        ("semantic", "check_refs"),
        ("terminology", "check_values"),
        ("group", "check_tolerance"),
        ("group", "check_cost"),
        ("group", "check_sites"),
    )


# --- where the plans come from ------------------------------------------------------


def hints_file(tmp_path, monkeypatch, text):
    monkeypatch.setenv("WARP_CONFIG_DIR", str(tmp_path))
    (tmp_path / "loom_hints.yaml").write_text(text, encoding="utf-8")


def test_the_release_annotation_wins_over_hints(warp_schema, monkeypatch):
    real = warp_adapter._annotation

    def annotated(element, key):
        if key == "warp_derivation" and getattr(element, "name", "") == "StatementSet":
            return "derive_projects derive_propositions"
        return real(element, key)

    monkeypatch.setattr(warp_adapter, "_annotation", annotated)
    plan = fresh(warp_schema).derivation_plan
    assert (plan.scripts, plan.source) == (
        ("derive_projects", "derive_propositions"),
        "schema",
    )


def test_hints_supply_a_plan_the_release_does_not(warp_schema, tmp_path, monkeypatch):
    hints_file(
        tmp_path,
        monkeypatch,
        "format: loom-warp-hints/1\npipeline:\n"
        "  derivation: derive_projects derive_propositions\n"
        "  checks: [check_refs.py]\n",
    )
    schema = fresh(warp_schema)
    assert schema.derivation_plan.source == "hints"
    assert schema.check_plan == (("group", "check_refs"),)


@pytest.mark.parametrize(
    "derivation, message",
    [
        ("derive_propositions derive_projects", "must end with derive_propositions"),
        ("derive_propositions", "leaves out derive_projects"),
        ("derive_magic derive_projects derive_propositions", "lacks: derive_magic"),
    ],
)
def test_a_plan_that_cannot_work_is_refused(
    warp_schema, tmp_path, monkeypatch, derivation, message
):
    hints_file(
        tmp_path,
        monkeypatch,
        f"format: loom-warp-hints/1\npipeline:\n  derivation: {derivation}\n",
    )
    with pytest.raises(hints.HintsError, match=message):
        fresh(warp_schema).derivation_plan


def test_no_plan_anywhere_is_refused(warp_schema, tmp_path, monkeypatch):
    hints_file(tmp_path, monkeypatch, "format: loom-warp-hints/1\n")
    with pytest.raises(hints.HintsError, match="declares no StatementSet.warp_checks"):
        fresh(warp_schema).check_plan


def test_hints_with_the_wrong_format_are_refused(tmp_path, monkeypatch):
    hints_file(tmp_path, monkeypatch, "format: something-else\n")
    with pytest.raises(hints.HintsError, match="format must be"):
        hints.load()
