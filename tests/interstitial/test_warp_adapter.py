"""Step 2: the import-aware WARP adapter, digests and the isolated worker."""
from __future__ import annotations

import copy
import shutil

import pytest
import yaml

from apps.warp.core import warp_adapter as wa
from apps.warp.core import warp_snapshot
from apps.warp.core.worker import warp_worker

GROUPS = ["causal", "interaction", "recommendation", "tolerance", "cost",
          "implementation", "criteria"]


def example(release, name):
    return yaml.safe_load((release.root / "examples" / name).read_text(encoding="utf-8"))


# --- registry ---------------------------------------------------------------------

def test_all_seven_groups_from_registry(warp_070_schema):
    groups = {g.name: g for g in warp_070_schema.groups}
    assert sorted(groups) == sorted(GROUPS)
    assert groups["causal"].statement_class == "CausalStatement"
    assert groups["causal"].statements_slot == "causal_statements"
    assert groups["causal"].propositions_slot == "causal_propositions"
    assert groups["causal"].predicate_enum == "CausalPredicateEnum"
    assert "prevents" in groups["causal"].predicates
    assert groups["implementation"].derivation_script == "derive_projects.py"
    assert groups["cost"].identity_extras == ("place", "predicate_qualifiers.phase",
                                              "predicate_qualifiers.reporting_level")
    assert groups["criteria"].identity_rule == "warp-criteria-identity/1"
    assert warp_070_schema.group_of_class("CausalStatement").name == "causal"


def test_core_groups_from_default_081_registry(warp_schema):
    groups = {g.name: g for g in warp_schema.groups}
    assert sorted(groups) == ["causal", "interaction"]
    assert groups["causal"].predicate_enum == "WarpCausalPredicateEnum"
    assert {"increases", "decreases", "inhibits"} <= set(groups["causal"].predicates)
    assert warp_schema.enum_values("WarpCausalPredicateEnum")["decreases"]["rosetta_template"]
    assert warp_schema.slot("EcoStudy", "study_design").role == "derived"
    assert warp_schema.slot("StudyAppraisal", "suggested_overall").role == "derived"
    assert warp_schema.slot("CriterionJudgement", "proposed_rating").role == "derived"


def test_new_registered_group_is_discovered_without_code_changes(tmp_path, warp_release):
    root = tmp_path / "release"
    for part in ("src", "config", "templates"):
        shutil.copytree(warp_release.root / part, root / part)
    rel_schema = warp_release.schema_path.relative_to(warp_release.root)
    schema_path = root / rel_schema
    if not schema_path.exists():
        shutil.copy2(warp_release.schema_path, schema_path)
    schema = yaml.safe_load(schema_path.read_text(encoding="utf-8"))
    schema["enums"]["PhenologyPredicateEnum"] = {"permissible_values": {"flowers_during": {}}}
    schema["classes"]["PhenologyStatement"] = {
        "is_a": "EcoStatement", "description": "When an organism does something.",
        "slot_usage": {"predicate": {"range": "PhenologyPredicateEnum"}},
        "annotations": {"warp_group": "phenology", "warp_statements_slot": "phenology_statements",
                        "warp_propositions_slot": "phenology_propositions",
                        "warp_proposition_class": "CausalProposition"}}
    attributes = schema["classes"]["StatementSet"].setdefault("attributes", {})
    attributes["phenology_statements"] = {"range": "PhenologyStatement", "multivalued": True,
                                          "inlined_as_list": True}
    attributes["phenology_propositions"] = {"range": "CausalProposition", "multivalued": True,
                                            "inlined_as_list": True}
    schema_path.write_text(yaml.safe_dump(schema, sort_keys=False), encoding="utf-8")
    snapshot = warp_snapshot.Snapshot(root, copy.deepcopy(warp_release.manifest), warp_release.config)
    schema_view = wa.WarpSchema(snapshot)
    group = schema_view.group("phenology")
    assert group.statement_class == "PhenologyStatement"
    assert group.predicates == ("flowers_during",)
    assert schema_view.slot("StatementSet", "phenology_propositions").role == "derived"
    digest = wa.build_digest(schema_view, ["phenology"])
    assert "PhenologyStatement (group phenology, list phenology_statements)" in digest


def test_unknown_group_names_the_registered_ones(warp_schema):
    with pytest.raises(KeyError, match="registered: causal"):
        warp_schema.group("phenology")


# --- slots --------------------------------------------------------------------------

def test_inherited_sepio_slots(warp_schema):
    subject = warp_schema.slot("CausalStatement", "subject")
    assert subject.required and subject.kind == "reference" and subject.reference_target == "node"
    assert warp_schema.slot("CausalStatement", "statementText").authorable
    evidence = warp_schema.slot("CausalStatement", "hasEvidenceLines")
    assert evidence.kind == "class" and evidence.range == "EcoEvidenceLine" and evidence.multivalued
    assert warp_schema.slot("EcoEvidenceLine", "directionOfEvidenceProvided").required


def test_imported_camo_fields(warp_schema):
    assert warp_schema.slot("CausalNode", "life_stage").kind == "enum"
    entity = warp_schema.slot("CausalNode", "entity_term")
    assert entity.ranges == ("uriorcurie", "string") and entity.required
    assert warp_schema.slot("StrengthAnnotation", "interval_lower").range == "float"
    assert warp_schema.slot("TemporalExtent", "observation_seasons").range == "SeasonEnum"
    assert warp_schema.rules("CausalNode")  # CAMO's composition rule is kept


def test_enums(warp_070_schema):
    scope = warp_070_schema.enum_values("SemanticUnitScopeEnum")
    assert {"assertional", "contingent", "prototypical", "universal", "unclear"} <= set(scope)
    assert "not_stated" in warp_070_schema.enum_values("WarpEvidenceTypeEnum")
    causal = warp_070_schema.enum_values("CausalPredicateEnum")
    assert causal["prevents"]["rosetta_template"]


def test_inlined_values_and_references(warp_070_schema):
    qualifiers = warp_070_schema.slot("CausalStatement", "predicate_qualifiers")
    assert qualifiers.kind == "class" and qualifiers.inlined
    justified = warp_070_schema.slot("RecommendationStatement", "justified_by")
    assert justified.kind == "reference" and justified.reference_target == "proposition"
    outcome = warp_070_schema.slot("CostStatement", "outcome_reported")
    assert outcome.reference_target == "statement"
    place = warp_070_schema.slot("CausalStatement", "place")
    assert place.kind == "curie" and "ISO3166-2" in place.allowed_prefixes


def test_roles_exclude_derived_tool_filled_and_unused(warp_070_schema):
    roles = {v.name: v.role for v in warp_070_schema.slots("CausalStatement")}
    assert roles["proposition"] == "derived"
    assert roles["original_text"] == roles["source_spans"] == roles["contributions"] == "tool_filled"
    assert roles["reportedIn"] == roles["recordMetadata"] == roles["id"] == "tool_filled"
    assert roles["strength"] == roles["score"] == roles["qualifier"] == "unused"
    assert roles["direction"] == "authored"  # CriteriaStatement's verdict needs it
    assert warp_070_schema.slot("CostStatement", "transferred_from").role == "derived"
    assert warp_070_schema.slot("StatementSet", "assessments").role == "derived"
    for group in warp_070_schema.groups:
        assert warp_070_schema.slot("StatementSet", group.propositions_slot).role == "derived"
        assert warp_070_schema.slot("StatementSet", group.statements_slot).role == "authored"
    camo = {v.name: v.role for v in warp_070_schema.slots("CausalNode")}
    assert camo["annotator"] == camo["embedding_vector"] == camo["source_spans"] == "tool_filled"


# --- digests ------------------------------------------------------------------------

def section(digest, heading):
    lines = digest.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading))
    end = next((i for i in range(start + 1, len(lines)) if lines[i] == ""), len(lines))
    return "\n".join(lines[start:end])


def test_digest_places_causal_details_where_warp_holds_them(warp_schema):
    digest = wa.build_digest(warp_schema, ["causal"])
    statement = section(digest, "CausalStatement (group causal")
    assert "  - dose: QuantityValue" in statement
    assert "  - dose_level: DoseLevelEnum" in statement
    assert "  - temporal_extent: TemporalExtent" in statement
    assert "  - predicate_qualifiers: CausalPredicateQualifiers" in statement
    assert "effect_strength: StrengthAnnotation" in section(digest, "CausalPredicateQualifiers:")
    strength = section(digest, "StrengthAnnotation:")
    for name in ("interval_lower", "interval_upper", "interval_level", "interval_type",
                 "significance", "p_value", "alpha", "analysis_method", "effect_metric"):
        assert f"  - {name}:" in strength
    assert "time_since_intervention_months" in section(digest, "TemporalExtent:")
    comparator_cls = warp_schema.slot("CausalStatement", "comparator").range
    assert "comparator_dose: QuantityValue" in section(digest, f"{comparator_cls}:")
    assert "SignificanceEnum:" in digest


def test_digest_excludes_derived_and_tool_filled(warp_070_schema):
    digest = wa.build_digest(warp_070_schema)
    statement = section(digest, "CausalStatement (group causal")
    for name in ("proposition", "original_text", "source_spans", "contributions", "reportedIn",
                 "recordMetadata", "strength", "score", "camo_edge_id"):
        assert f"  - {name}:" not in statement
    assert "  - transferred_from:" not in section(digest, "CostStatement (group cost")
    classes = digest.split("\nCLASSES\n")[1].split("\nENUMS\n")[0]
    assert "_propositions" not in classes and "SynthesisAssessment" not in classes
    assert "never written" in digest  # the reference contract is stated
    assert "handle: proposition" in section(digest, "RecommendationStatement (group recommendation")
    for group in GROUPS:
        assert f"(group {group}," in digest


def test_template_digest(warp_schema):
    text = wa.template_digest(warp_schema, ["population_of_taxon"])
    assert "var taxon" in text and "prefixes NCBITaxon" in text
    with pytest.raises(KeyError):
        wa.template_digest(warp_schema, ["no_such_template"])


# --- validation and inspection --------------------------------------------------------

def test_released_examples_validate_as_statement_sets(warp_release, warp_schema):
    for path in sorted((warp_release.root / "examples").glob("*.yaml")):
        result = warp_schema.inspect(yaml.safe_load(path.read_text(encoding="utf-8")))
        assert result.valid is True, (path.name, result.validation_messages)
        assert not result.unknown and not result.unused, path.name


def test_inspection_reports_groups_and_derived_records(warp_070_release, warp_070_schema):
    result = warp_070_schema.inspect(example(warp_070_release, "recommendation_statements.derived.yaml"))
    assert result.groups["recommendation"] == {"statements": 5, "propositions": 4}
    assert "recommendation_propositions" in result.derived_present
    assert "assessments" in result.derived_present


def test_unknown_fields_are_reported_and_fail_validation(warp_release, warp_schema):
    data = example(warp_release, "bloodroot_statements.yaml")
    data["causal_statements"][0]["predicate_qualifiers"]["significance_note"] = "p<0.05"
    data["causal_statements"][0]["claimant"] = "org:dfo"
    result = warp_schema.inspect(data)
    paths = sorted(p.path for p in result.unknown)
    assert paths == ["causal_statements[0].claimant",
                     "causal_statements[0].predicate_qualifiers.significance_note"]
    assert result.valid is False


def test_not_a_causal_graph(warp_release, warp_schema):
    data = example(warp_release, "kramer1995_statements.yaml")
    assert warp_schema.validate(data)[0] is True
    valid, messages = warp_schema.validate({"graph_id": "g", "nodes": [], "edges": []})
    assert valid is False and messages


def test_open_schema_is_cached_per_snapshot(warp_release):
    assert wa.open_schema(warp_release) is wa.open_schema(warp_release)


# --- worker -------------------------------------------------------------------------

def test_worker_runs_released_checks(warp_release):
    with warp_worker.WorkerClient(warp_release.root) as worker:
        files = [warp_release.root / "examples" / "bloodroot_statements.derived.yaml",
                 warp_release.root / "examples" / "bloodroot_assessment.yaml"]
        appraisal = warp_release.root / "examples" / "murphy2005_appraisal.derived.yaml"
        scheme = warp_release.root / "vocab" / "appraisal" / "ceecat-0.3.yaml"
        if appraisal.exists():
            files.append(appraisal)
        if scheme.exists():
            files.append(scheme)
        first = worker.run("check_refs", files)
        assert first.ok and "0 unresolved" in first.stdout
        assert worker.run("check_statements", files).ok


def fake_release(root, marker):
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "probe.py").write_text(
        "import sys\nMARK = %r\n\ndef main(argv=None):\n    print(MARK, *(argv or []))\n"
        "    return 0\n" % marker, encoding="utf-8")
    (root / "scripts" / "boom.py").write_text(
        "def main(argv=None):\n    raise RuntimeError('broken script')\n", encoding="utf-8")
    (root / "scripts" / "exits.py").write_text(
        "import sys\ndef main(argv=None):\n    sys.exit(3)\n", encoding="utf-8")


def test_two_snapshots_do_not_share_modules(tmp_path):
    fake_release(tmp_path / "a", "release-a")
    fake_release(tmp_path / "b", "release-b")
    with warp_worker.WorkerClient(tmp_path / "a") as a, warp_worker.WorkerClient(tmp_path / "b") as b:
        assert a.run("probe", ["x"]).stdout.strip() == "release-a x"
        assert b.run("probe", ["y"]).stdout.strip() == "release-b y"
        assert a.run("probe", []).stdout.strip() == "release-a"


def test_script_failures_are_results_and_the_worker_survives(tmp_path):
    fake_release(tmp_path / "a", "release-a")
    with warp_worker.WorkerClient(tmp_path / "a") as worker:
        failed = worker.run("boom", [])
        assert failed.exit == 1 and "broken script" in failed.stderr
        assert worker.run("exits", []).exit == 3
        assert worker.run("probe", []).ok
        with pytest.raises(warp_worker.WorkerError, match="no scripts/missing.py"):
            worker.run("missing", [])
        with pytest.raises(warp_worker.WorkerError, match="not a script name"):
            worker.run("../evil", [])


def test_worker_restarts_after_its_process_dies(tmp_path):
    fake_release(tmp_path / "a", "release-a")
    with warp_worker.WorkerClient(tmp_path / "a") as worker:
        assert worker.run("probe", []).ok
        worker._process.kill()
        worker._process.wait()
        assert worker.run("probe", []).stdout.strip() == "release-a"


def test_one_process_per_call_mode(tmp_path):
    fake_release(tmp_path / "a", "release-a")
    root = tmp_path / "a"
    (root / "scripts" / "probe.py").write_text(
        "import sys\n\ndef main(argv=None):\n    print('once', *(argv or []))\n    return 0\n\n"
        "if __name__ == '__main__':\n    sys.exit(main(sys.argv[1:]))\n", encoding="utf-8")
    result = warp_worker.WorkerClient(root, persistent=False).run("probe", ["z"])
    assert result.ok and result.stdout.strip() == "once z"
