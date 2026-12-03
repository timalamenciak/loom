"""Pattern discovery and the saturation analysis: reproducible, and careful.

The corpora here are synthetic record sets built in the test, not papers, so
every number is exact and every run is reproducible from its seed. That is the
point: an analysis whose results depend on which machine it ran on could not
support an argument about saturation either way.

The test that matters most is
`test_one_view_can_saturate_while_another_does_not`, because it is the reason
the module reports several abstraction levels instead of one.
"""
from __future__ import annotations

import csv
import json

import pytest

from apps.interstitial.engine.research import corpus_discover as discover

# --- synthetic corpora ---------------------------------------------------------------------

def finding_records(doc_id, finding_id, *, dependency, surface, roles=("source_entity",
                                                                       "target_entity"),
                    operations=("COPY",), evidence="copied", predicate=None, voice="active",
                    section="results", journal=None, year=None, review="unreviewed",
                    corrected=False, problems=(), sentence=None, negation=False):
    """Every record type one finding contributes, as the export writes them."""
    sentence_id = f"isent:{doc_id}:{finding_id}"
    sentence = sentence or f"{doc_id} {finding_id} sentence."
    rows = {
        "interstitial_sentences": [{
            "sentence_id": sentence_id, "doc_id": doc_id, "paper_id": f"paper-{doc_id}",
            "finding_id": finding_id, "sentence": sentence, "kind": "result",
            "attribution": "authors_data", "review_status": review,
            "extraction_checks": {"section": section},
            "revisions": ([{"action": "corrected", "agent": "human"}] if corrected else [])}],
        "patterns": [
            {"sentence_id": sentence_id, "level": "dependency", "available": True,
             "pattern_id": f"pat:depe:{dependency}", "pattern": dependency},
            {"sentence_id": sentence_id, "level": "surface", "available": True,
             "pattern_id": f"pat:surf:{surface}", "pattern": surface},
            {"sentence_id": sentence_id, "level": "lemma", "available": True,
             "pattern_id": f"pat:lemm:{surface}", "pattern": surface},
            {"sentence_id": sentence_id, "level": "pos", "available": True,
             "pattern_id": f"pat:pos:{dependency}", "pattern": dependency},
            {"sentence_id": sentence_id, "level": "semantic_role", "available": True,
             "pattern_id": f"pat:sema:{'-'.join(roles)}",
             "pattern": " -> ".join(roles)}],
        # A problem belongs to one alignment, as it does in a real record, so
        # it is attached to the first role rather than to every one of them.
        "alignments": [
            {"sentence_id": sentence_id, "finding_id": finding_id, "role": role,
             "operations": list(operations), "evidence_class": evidence,
             "status": "valid", "problems": list(problems) if index == 0 else [],
             "sentence_spans": [{"text": f"{role} filler {finding_id}"}],
             "source_spans": [{"text": f"source for {finding_id}"}]}
            for index, role in enumerate(roles)],
        "parses": [{
            "unit": "interstitial_sentence", "sentence_id": sentence_id,
            "sentences": [{"voice": voice, "negation": ([{"text": "not"}] if negation else []),
                           "modals": [], "conditionals": [], "comparatives": [],
                           "coordinated_clauses": [], "root": {"pos": "VERB"},
                           "dependency_tree": {"i": 0, "text": "root"}}]}],
        "controlled_sentences": ([{
            "sentence_id": sentence_id, "finding_id": finding_id,
            "parse_status": "parsed", "controlled_sentence": "[a] OBSERVED CAUSES [b] .",
            "record": {"predicate": predicate, "modality": {"token": "OBSERVED"},
                       "negated": False, "contexts": []}}] if predicate else []),
        "documents": [{"doc_id": doc_id, "journal": journal, "year": year}],
    }
    return rows


def corpus(*groups):
    """Merge finding record sets into one collected corpus."""
    collected: dict[str, list] = {}
    seen_documents = set()
    for rows in groups:
        for name, records in rows.items():
            if name == "documents":
                for record in records:
                    if record["doc_id"] in seen_documents:
                        continue
                    seen_documents.add(record["doc_id"])
                    collected.setdefault(name, []).append(record)
                continue
            collected.setdefault(name, []).extend(records)
    return collected


CAUSAL = {"name": "INCREASES", "family": "influence", "direction": "positive",
          "causal": True, "null_result": False}
ASSOCIATIVE = {"name": "ASSOCIATED_WITH", "family": "association", "direction": "unspecified",
               "causal": False, "null_result": False}


@pytest.fixture()
def repeated():
    """Four documents, each with the same two structures and new wording each time.

    The corpus a saturation analysis would like to find: the structures repeat
    and only the words change.
    """
    groups = []
    for number in range(1, 5):
        doc = f"doc:{number}"
        groups.append(finding_records(doc, "f1", dependency="A", surface=f"w{number}a",
                                      journal="Restoration Ecology", year=2019 + number,
                                      predicate=CAUSAL))
        groups.append(finding_records(doc, "f2", dependency="B", surface=f"w{number}b",
                                      roles=("source_entity", "target_entity", "modality"),
                                      journal="Restoration Ecology", year=2019 + number,
                                      predicate=ASSOCIATIVE, section="discussion"))
    return discover.from_records(corpus(*groups))


# --- loading -----------------------------------------------------------------------------------

def test_a_finding_is_assembled_from_every_record_type(repeated):
    assert len(repeated) == 8
    found = next(finding for finding in repeated if finding.sentence_id.endswith("doc:1:f1"))
    assert found.doc_id == "doc:1" and found.journal == "Restoration Ecology"
    assert found.section == "results" and found.kind == "result"
    assert sorted(found.patterns) == ["dependency", "lemma", "pos", "semantic_role", "surface"]
    assert found.roles == ("source_entity", "target_entity")
    assert found.operations == [("source_entity", ("COPY",)),
                                ("target_entity", ("COPY",))]
    assert found.predicate["family"] == "influence"
    assert found.grammar["voice"] == "active" and found.grammar["negation"] is False
    assert found.evidence_classes == ("copied",)


def test_an_export_directory_can_be_analysed_on_its_own(tmp_path, repeated):
    """The reproducible path: an analysis needs the files and nothing else."""
    records = corpus(finding_records("doc:1", "f1", dependency="A", surface="w1"))
    for name, filename in (("documents", "documents.jsonl"),
                           ("interstitial_sentences", "interstitial_sentences.jsonl"),
                           ("patterns", "patterns.jsonl"), ("alignments", "alignments.jsonl"),
                           ("parses", "parses.jsonl")):
        (tmp_path / filename).write_text(
            "".join(json.dumps(row) + "\n" for row in records.get(name, [])),
            encoding="utf-8")
    found = discover.load_export(tmp_path)
    assert len(found) == 1 and found[0].doc_id == "doc:1"
    assert found[0].patterns["dependency"]["pattern"] == "A"
    # A missing file is an absent record type, not a crash.
    assert discover.load_export(tmp_path / "nothing") == []


def test_a_domain_is_used_where_metadata_permits(repeated):
    records = corpus(finding_records("doc:1", "f1", dependency="A", surface="w1"))
    without = discover.from_records(records)
    assert without[0].domain is None
    with_domain = discover.from_records(records, domains={"doc:1": "restoration"})
    assert with_domain[0].domain == "restoration"


# --- several abstractions, none privileged -------------------------------------------------------

def test_every_view_declares_what_it_abstracts_away():
    assert set(discover.VIEWS) >= {"dependency", "semantic_role", "predicate_family",
                                   "operation_sequence", "feature_combination", "pos",
                                   "lemma", "surface"}
    for view in discover.VIEWS.values():
        assert view.abstraction in ("lexical", "grammatical", "semantic", "transformation",
                                    "mixed")
        assert view.description.strip() and callable(view.key)
    assert set(discover.STRUCTURAL_VIEWS) < set(discover.VIEWS)
    assert "surface" not in discover.STRUCTURAL_VIEWS
    assert discover.STRUCTURE_REFERENCE in discover.STRUCTURAL_VIEWS


def test_each_view_groups_the_same_corpus_differently(repeated):
    counts = {}
    for view in ("dependency", "semantic_role", "predicate_family", "operation_sequence",
                 "feature_combination", "surface"):
        found = discover.families(repeated, view=view, minimum=1)
        counts[view] = len(found)
    assert counts["dependency"] == 2            # two structures, repeated
    assert counts["surface"] == 8               # every wording is its own
    assert counts["predicate_family"] == 2      # one causal, one associative
    assert counts["semantic_role"] == 2
    assert counts["operation_sequence"] == 2
    assert counts["feature_combination"] == 2


def test_a_view_with_nothing_to_read_reports_no_families():
    records = corpus(finding_records("doc:1", "f1", dependency="A", surface="w1"))
    findings = discover.from_records(records)        # no controlled sentence
    assert discover.families(findings, view="predicate_family", minimum=1) == []


def test_an_unknown_view_is_refused(repeated):
    with pytest.raises(ValueError, match="unknown view"):
        discover.analyse(repeated, views=["vibes"])


# --- family statistics ----------------------------------------------------------------------------

def test_a_family_counts_what_it_is_made_of(repeated):
    found = discover.families(repeated, view="dependency", minimum=1)
    family = next(record for record in found if record["key"] == "pat:depe:A")
    assert family["occurrences"] == 4 and family["documents"] == 4
    assert family["journals"] == ["Restoration Ecology"] and family["journal_count"] == 1
    assert family["metadata_available"] == {"journal": True, "domain": False}
    assert family["sections"] == {"results": 4}
    assert family["lexical_diversity"]["distinct_surface_patterns"] == 4
    assert family["lexical_diversity"]["surface_patterns_per_occurrence"] == 1.0
    assert family["lexical_diversity"]["filler_type_token_ratio"] is not None
    assert family["operations"] == {"COPY": 8}
    assert family["evidence_classes"] == {"copied": 4}
    assert family["semantic_consistency"]["role_set_agreement"] == 1.0
    assert family["semantic_consistency"]["predicate_family_agreement"] == 1.0
    assert family["error_rate"] == 0.0
    assert len(family["members"]) == 4 and len(family["examples"]) == 3
    assert family["family_id"].startswith("fam:dependency:")


def test_validation_and_correction_rates_come_from_the_review_history():
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1", review="accepted"),
              finding_records("doc:1", "f2", dependency="A", surface="w2", review="rejected",
                              corrected=True),
              finding_records("doc:2", "f1", dependency="A", surface="w3",
                              review="unreviewed")]
    findings = discover.from_records(corpus(*groups))
    family = discover.families(findings, view="dependency", minimum=1)[0]
    assert family["validation"] == {"reviewed": 2, "accepted": 1, "rejected": 1,
                                    "corrected": 1, "validation_rate": 0.667,
                                    "correction_rate": 0.333}


def test_problems_in_the_members_become_the_familys_error_rate():
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1",
                              problems=["modality_lost"]),
              finding_records("doc:1", "f2", dependency="A", surface="w2")]
    findings = discover.from_records(corpus(*groups))
    family = discover.families(findings, view="dependency", minimum=1)[0]
    assert family["error_rate"] == 0.5
    assert family["problems"] == {"alignment:modality_lost": 1}


def test_a_structurally_tight_family_can_be_semantically_mixed():
    """The number this module exists to show, rather than average away."""
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1", predicate=CAUSAL),
              finding_records("doc:1", "f2", dependency="A", surface="w2",
                              predicate=ASSOCIATIVE),
              finding_records("doc:2", "f1", dependency="A", surface="w3",
                              predicate=ASSOCIATIVE)]
    findings = discover.from_records(corpus(*groups))
    family = discover.families(findings, view="dependency", minimum=1)[0]
    assert family["occurrences"] == 3
    assert family["semantic_consistency"]["predicate_family_agreement"] == 0.667
    assert family["semantic_consistency"]["overall"] < 1.0


def test_minimum_support_is_configuration_not_a_rule(repeated):
    assert len(discover.families(repeated, view="surface", minimum=1)) == 8
    assert discover.families(repeated, view="surface", minimum=2) == []
    assert len(discover.families(repeated, view="dependency", minimum=4)) == 2
    assert discover.families(repeated, view="dependency", minimum=5) == []


# --- novelty: a new structure against a new wording ---------------------------------------------------

def test_a_new_wording_over_a_known_structure_is_not_a_new_pattern():
    """Conflating the two is the easiest way to make saturation impossible."""
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1"),
              finding_records("doc:2", "f1", dependency="A", surface="w2"),
              finding_records("doc:3", "f1", dependency="B", surface="w3")]
    findings = discover.from_records(corpus(*groups))
    order = ["doc:1", "doc:2", "doc:3"]
    surface = discover.novelty(findings, view="surface", order=order)
    assert [entry["novelty"] for entry in surface] == [
        "novel_structure",      # the first brings structure A with it
        "lexical_variation",    # a new wording of a structure already seen
        "novel_structure"]      # a new wording and a new structure
    structural = discover.novelty(findings, view="dependency", order=order)
    assert [entry["novelty"] for entry in structural] == [
        "novel_structure", "seen", "novel_structure"]
    assert [entry["document_position"] for entry in structural] == [1, 2, 3]


def test_one_view_can_saturate_while_another_does_not(repeated):
    """Why several abstraction levels are reported instead of one.

    The same corpus, two views: the structures stop being new after the first
    document and the wordings never stop. A module that reported only one of
    these would have decided the saturation question by choosing a
    representation.
    """
    analysis = discover.analyse(repeated, views=["dependency", "surface"], iterations=10,
                                minimum=1, seed=7)
    structural = analysis["saturation"]["dependency"]
    lexical = analysis["saturation"]["surface"]
    assert structural["distinct_patterns"] == 2 and lexical["distinct_patterns"] == 8
    assert structural["new_patterns_first_document"] == 2
    assert structural["new_patterns_last_document"] == 0.0
    assert lexical["new_patterns_first_document"] == 2
    assert lexical["new_patterns_last_document"] == 2
    # And the novelty split says the same thing about the lexical view.
    novel = {entry["novelty"] for entry in analysis["novelty"]["surface"]}
    assert novel == {"novel_structure", "lexical_variation"}
    assert all(entry["novelty"] in ("novel_structure", "seen")
               for entry in analysis["novelty"]["dependency"])


# --- saturation curves ------------------------------------------------------------------------------

def test_a_discovery_curve_is_reproducible_from_its_seed(repeated):
    first = discover.discovery_curve(repeated, view="dependency", iterations=15, seed=11)
    again = discover.discovery_curve(repeated, view="dependency", iterations=15, seed=11)
    assert first == again
    other = discover.discovery_curve(repeated, view="surface", iterations=15, seed=12)
    assert other["seed"] == 12 and other["iterations"] == 15


def test_a_curve_is_monotonic_and_ends_at_the_total(repeated):
    found = discover.discovery_curve(repeated, view="surface", iterations=12, seed=3)
    means = [point["patterns_mean"] for point in found["curve"]]
    assert means == sorted(means)
    assert found["curve"][-1]["patterns_mean"] == found["distinct_patterns"]
    for point in found["curve"]:
        assert point["patterns_min"] <= point["patterns_mean"] <= point["patterns_max"]
    assert len(found["curve"]) == 4          # one point per document
    assert "does not demonstrate it" in found["interpretation"]


def test_rarefaction_asks_the_same_question_without_an_ordering(repeated):
    found = discover.rarefaction(repeated, view="dependency", iterations=20, seed=5)
    sizes = [point["documents"] for point in found["curve"]]
    assert sizes == [1, 2, 3, 4]
    means = [point["patterns_mean"] for point in found["curve"]]
    assert means == sorted(means)
    assert found["curve"][-1]["patterns_mean"] == 2.0      # every document holds both
    assert found == discover.rarefaction(repeated, view="dependency", iterations=20, seed=5)


def test_curves_over_one_document_are_degenerate_and_still_honest():
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1"),
              finding_records("doc:1", "f2", dependency="B", surface="w2")]
    findings = discover.from_records(corpus(*groups))
    found = discover.discovery_curve(findings, view="dependency", iterations=5, seed=1)
    assert found["documents"] == 1 and len(found["curve"]) == 1
    assert found["new_patterns_first_document"] == found["new_patterns_last_document"] == 2
    assert found["ratio_last_to_first"] == 1.0


# --- comparisons --------------------------------------------------------------------------------------

def test_discovery_is_comparable_across_sections_and_journals():
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1", section="results",
                              journal="Journal A"),
              finding_records("doc:1", "f2", dependency="B", surface="w2", section="methods",
                              journal="Journal A"),
              finding_records("doc:2", "f1", dependency="A", surface="w3", section="results",
                              journal="Journal B")]
    findings = discover.from_records(corpus(*groups))
    sections = discover.compare(findings, view="dependency", by="section", minimum=1)
    assert sections["available"] is True
    rows = {row["section"]: row for row in sections["groups"]}
    assert rows["results"]["findings"] == 2 and rows["results"]["distinct_patterns"] == 1
    assert rows["methods"]["distinct_patterns"] == 1
    assert sections["patterns_shared_by_all_groups"] == 0
    assert "fewer documents" in sections["caveat"]
    journals = discover.compare(findings, view="dependency", by="journal", minimum=1)
    assert {row["journal"] for row in journals["groups"]} == {"Journal A", "Journal B"}
    assert journals["patterns_shared_by_all_groups"] == 1


def test_a_comparison_without_the_metadata_says_so_rather_than_inventing_it(repeated):
    found = discover.compare(repeated, view="dependency", by="domain")
    assert found["available"] is False
    assert "no finding in this corpus carries a domain" in found["reason"]
    assert found["groups"] == []
    with pytest.raises(ValueError):
        discover.compare(repeated, view="dependency", by="vibes")


# --- configuration and caveats ---------------------------------------------------------------------------

def test_every_analysis_records_the_configuration_that_produced_it(repeated):
    analysis = discover.analyse(repeated, views=["dependency"], minimum=3, iterations=8,
                                seed=99, note="a note")
    config = analysis["configuration"]
    assert config["format"] == discover.CONFIG_FORMAT
    assert config["views"] == ["dependency"]
    assert config["minimum_support"] == 3 and config["iterations"] == 8
    assert config["seed"] == 99 and config["note"] == "a note"
    assert config["corpus"] == {"findings": 8, "documents": 4, "journals": 1,
                                "digest": config["corpus"]["digest"]}
    assert config["view_definitions"]["dependency"]["structural"] is True
    assert config["structure_reference"] == discover.STRUCTURE_REFERENCE
    assert config["pattern_versions"]["cnl_registry"]
    assert len(config["caveats"]) >= 5


def test_the_corpus_digest_distinguishes_two_corpora(repeated):
    half = repeated[:4]
    first = discover.configuration(views=["dependency"], findings=repeated)
    second = discover.configuration(views=["dependency"], findings=half)
    assert first["corpus"]["digest"] != second["corpus"]["digest"]
    assert first["corpus"]["digest"] == discover.configuration(
        views=["dependency"], findings=list(reversed(repeated)))["corpus"]["digest"]


def test_saturation_is_never_reported_as_established(repeated):
    analysis = discover.analyse(repeated, views=["dependency"], iterations=5, minimum=1)
    text = json.dumps(analysis)
    assert "does not demonstrate it" in text
    assert "hypothesis" in " ".join(discover.CAVEATS)
    assert "not a measured extraction result" in " ".join(discover.CAVEATS)
    for caveat in discover.CAVEATS:
        assert caveat in analysis["summary"]["caveats"]


# --- automation opportunity -------------------------------------------------------------------------------

def test_a_consistent_copying_family_is_a_deterministic_candidate(repeated):
    analysis = discover.analyse(repeated, views=["dependency"], iterations=5, minimum=1)
    assessment = {entry["family_id"]: entry for entry in analysis["assessment"]["dependency"]}
    assert all(entry["deterministic_candidate"] for entry in assessment.values())
    entry = next(iter(assessment.values()))
    assert entry["blocked_by"] == []
    coverage = entry["estimated_rule_coverage"]
    assert coverage["estimate"] is True and coverage["empirically_validated"] is False
    assert coverage["share_of_findings"] == 0.5         # four of eight findings
    assert "not a measured extraction result" in coverage["basis"]


def test_an_inferring_or_inconsistent_family_is_not_a_candidate():
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1",
                              operations=("COPY", "INFER"), evidence="inferred",
                              predicate=CAUSAL),
              finding_records("doc:2", "f1", dependency="A", surface="w2",
                              operations=("COPY", "INFER"), evidence="inferred",
                              predicate=ASSOCIATIVE)]
    findings = discover.from_records(corpus(*groups))
    family = discover.families(findings, view="dependency", minimum=1)[0]
    entry = discover.assess(family, total_findings=2)
    assert entry["deterministic_candidate"] is False
    assert any("declare inference" in reason for reason in entry["blocked_by"])


def test_a_semantically_mixed_family_is_blocked_on_consistency():
    """Consistency is a mean over the measures that exist, so one of them
    disagreeing is not enough to block a family; this is what is."""
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1",
                              roles=("source_entity",), predicate=CAUSAL,
                              evidence="copied"),
              finding_records("doc:2", "f1", dependency="A", surface="w2",
                              roles=("target_entity", "modality"), predicate=ASSOCIATIVE,
                              evidence="explicated"),
              finding_records("doc:3", "f1", dependency="A", surface="w3",
                              roles=("conditionality",), predicate=None,
                              evidence="unclassified")]
    findings = discover.from_records(corpus(*groups))
    family = discover.families(findings, view="dependency", minimum=1)[0]
    assert family["semantic_consistency"]["overall"] < 0.8
    entry = discover.assess(family, total_findings=3)
    assert entry["deterministic_candidate"] is False
    assert any("semantic consistency" in reason for reason in entry["blocked_by"])


def test_an_error_prone_family_is_not_a_candidate_either():
    groups = [finding_records("doc:1", "f1", dependency="A", surface="w1",
                              problems=["modality_lost"], predicate=CAUSAL),
              finding_records("doc:2", "f1", dependency="A", surface="w2",
                              problems=["negation_dropped"], predicate=CAUSAL)]
    findings = discover.from_records(corpus(*groups))
    family = discover.families(findings, view="dependency", minimum=1)[0]
    entry = discover.assess(family, total_findings=2)
    assert entry["deterministic_candidate"] is False
    assert any("above the configured ceiling" in reason for reason in entry["blocked_by"])
    assert entry["ambiguity_signals"]
    # The thresholds are configuration: loosen it and the verdict changes.
    loose = discover.assess(family, total_findings=2, error_ceiling=1.0)
    assert loose["deterministic_candidate"] is True


def test_a_lexical_family_is_never_a_deterministic_candidate(repeated):
    found = discover.families(repeated, view="surface", minimum=1)[0]
    entry = discover.assess(found, total_findings=8)
    assert entry["deterministic_candidate"] is False
    assert any("the view is lexical" in reason for reason in entry["blocked_by"])


# --- labelling, with its history ---------------------------------------------------------------------------

def test_labelling_a_family_keeps_every_earlier_name(tmp_path):
    store = discover.load_labels(tmp_path / "labels.json")
    assert store["format"] == discover.LABELS_FORMAT
    discover.label(store, "fam:x", label="simple causal", by="A. Reviewer")
    discover.label(store, "fam:x", label="direct causal", note="renamed after review",
                   status="confirmed", by="A. Reviewer")
    entry = store["families"]["fam:x"]
    assert entry["label"] == "direct causal" and entry["status"] == "confirmed"
    assert len(entry["revisions"]) == 2
    assert entry["revisions"][0]["after"]["label"] == "simple causal"
    assert entry["revisions"][1]["before"]["label"] == "simple causal"
    assert all(revision["agent"] == "human" for revision in entry["revisions"])
    discover.save_labels(tmp_path / "labels.json", store)
    assert discover.load_labels(tmp_path / "labels.json") == store


def test_a_label_may_come_from_a_model_and_says_so(tmp_path):
    store = discover.load_labels(tmp_path / "labels.json")
    discover.label(store, "fam:x", label="a suggested name", by="claude-opus-5",
                   agent="llm")
    revision = store["families"]["fam:x"]["revisions"][0]
    assert revision["agent"] == "llm" and revision["by"] == "claude-opus-5"
    with pytest.raises(ValueError):
        discover.label(store, "fam:x", label="x", agent="oracle")


def test_merging_and_splitting_preserve_both_sides(tmp_path):
    store = discover.load_labels(tmp_path / "labels.json")
    discover.merge(store, ["fam:a", "fam:b"], into="fam:c", note="one structure")
    assert store["families"]["fam:a"]["merged_into"] == "fam:c"
    assert store["families"]["fam:a"]["status"] == "merged"
    assert store["families"]["fam:c"]["merged_from"] == ["fam:a", "fam:b"]
    assert store["families"]["fam:a"]["revisions"][0]["action"] == "merged"
    discover.split(store, "fam:d", into=["fam:e", "fam:f"], note="two readings")
    assert store["families"]["fam:d"]["split_into"] == ["fam:e", "fam:f"]
    assert store["families"]["fam:d"]["status"] == "split"
    assert store["families"]["fam:e"]["split_from"] == "fam:d"
    # Nothing was deleted: every family is still in the store with its history.
    assert set(store["families"]) == {"fam:a", "fam:b", "fam:c", "fam:d", "fam:e", "fam:f"}


def test_labels_can_be_attached_to_an_analysis_for_display(repeated, tmp_path):
    analysis = discover.analyse(repeated, views=["dependency"], iterations=5, minimum=1)
    store = discover.load_labels(tmp_path / "labels.json")
    family_id = analysis["families"]["dependency"][0]["family_id"]
    discover.label(store, family_id, label="the common one")
    shown = discover.with_labels(analysis, store)
    assert shown["families"]["dependency"][0]["labelling"]["label"] == "the common one"
    assert shown["families"]["dependency"][1]["labelling"] is None
    assert "labelling" not in analysis["families"]["dependency"][0]      # not mutated


# --- exports ---------------------------------------------------------------------------------------------------

def test_the_analysis_exports_as_jsonl_and_csv(repeated, tmp_path):
    analysis = discover.analyse(repeated, views=["dependency", "surface"], iterations=6,
                                minimum=1, seed=4)
    store = discover.load_labels(tmp_path / "labels.json")
    discover.label(store, analysis["families"]["dependency"][0]["family_id"], label="A")
    manifest = discover.write(analysis, tmp_path / "out", labels=store)
    names = {entry["file"] for entry in manifest["files"]}
    assert names == {"pattern_families.jsonl", "examples.jsonl", "saturation.jsonl",
                     "novelty.jsonl", "comparisons.jsonl", "automation_assessment.jsonl",
                     "pattern_families.csv", "saturation.csv"}
    for name in names:
        assert (tmp_path / "out" / name).is_file()
    for extra in ("configuration.json", "summary.json", "README.md", "manifest.json"):
        assert (tmp_path / "out" / extra).is_file()
    families = [json.loads(line) for line in
                (tmp_path / "out" / "pattern_families.jsonl").read_text(
                    encoding="utf-8").splitlines()]
    assert len(families) == 10          # two structural plus eight lexical
    rows = list(csv.DictReader((tmp_path / "out" / "pattern_families.csv").open(
        encoding="utf-8")))
    assert len(rows) == 10 and set(rows[0]) == set(discover.FAMILY_COLUMNS)
    assert any(row["label"] == "A" for row in rows)
    assert any(row["deterministic_candidate"] == "True" for row in rows)
    curves = list(csv.DictReader((tmp_path / "out" / "saturation.csv").open(encoding="utf-8")))
    assert {row["kind"] for row in curves} == {"cumulative_discovery", "rarefaction"}
    assert all(row["seed"] == "4" for row in curves)
    config = json.loads((tmp_path / "out" / "configuration.json").read_text(encoding="utf-8"))
    assert config["seed"] == 4 and config["caveats"]
    assert "hypothesis under test" in (tmp_path / "out" / "README.md").read_text(
        encoding="utf-8")


def test_the_examples_export_carries_enough_to_inspect_a_family(repeated, tmp_path):
    analysis = discover.analyse(repeated, views=["dependency"], iterations=5, minimum=1)
    discover.write(analysis, tmp_path / "out")
    examples = [json.loads(line) for line in
                (tmp_path / "out" / "examples.jsonl").read_text(
                    encoding="utf-8").splitlines()]
    assert examples
    example = examples[0]
    assert example["family_id"].startswith("fam:dependency:")
    assert example["sentence"] and example["source_passages"]
    assert example["roles"] and example["dependency_tree"]
    assert "voice" in example and "review_status" in example


# --- the guarantee -----------------------------------------------------------------------------------------------

def test_the_analysis_needs_no_model():
    """A corpus analysis that needed a model could not be reproducible."""
    import pathlib

    from apps.interstitial.engine.research import corpus_discover
    source = pathlib.Path(corpus_discover.__file__).read_text(encoding="utf-8")
    for forbidden in ("anthropic", "openai", "make_caller", "ModelCaller", "caller.call",
                      "warp_prompts"):
        assert forbidden not in source, forbidden


def test_the_whole_analysis_is_json_serializable(repeated):
    analysis = discover.analyse(repeated, views=list(discover.STRUCTURAL_VIEWS),
                                iterations=4, minimum=1)
    assert json.loads(json.dumps(analysis)) == analysis
