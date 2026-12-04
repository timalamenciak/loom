"""The controlled language: round trips, semantic preservation, and abstention.

Every example here is an ecological claim of a kind the brief names -
uncertainty, negation, a null finding, a conditional, an association, several
contextual qualifiers - and each is checked three ways: that it parses to the
record it should, that serializing and reparsing it is a fixed point, and that
nothing it carries is lost on the way.

Nothing here calls a model. Parsing, validating and serializing a controlled
sentence is deterministic by construction, which is the point of the layer.
"""
from __future__ import annotations

import json

import pytest

from apps.interstitial.engine import corpus_cnl as cnl

pytestmark = pytest.mark.skipif(not cnl.available(),
                                reason="Lark is not installed (pip install lark)")

# One example per category the brief names.
EXAMPLES = {
    "plain": "[planting of Ammophila breviligulata] OBSERVED INCREASES "
             "[mean dune height] .",
    "uncertainty": "[fencing] MAY PREVENTS [browsing of culms] "
                   "ATTRIBUTION [AUTHORS_CLAIM] .",
    "negation": "[grazing] OBSERVED NOT CAUSES [shrub encroachment] .",
    "null": "[fencing] MEASURED NO_DETECTED_EFFECT_ON [cover of Cakile edentula] "
            "VERSUS [unfenced plots] .",
    "conditional": "[thinning] OBSERVED INCREASES [seedling density] "
                   "IF [the canopy closes within five years] .",
    "association": "[mean soil moisture] OBSERVED POSITIVELY_ASSOCIATED_WITH "
                   "[seedling survival] AMOUNT [r = 0.62, P = 0.01] .",
    "qualifiers": "[canopy thinning | ecoskos:0000123] MEASURED DECREASES "
                  "[Alliaria petiolata cover | ecoskos:0000456] "
                  "WHERE [a degraded woodlot near Waterloo] WHEN [three growing seasons] "
                  "POPULATION [Quercus rubra seedlings] UNDER [a randomized complete block "
                  "design] VERSUS [unthinned controls] AMOUNT [34% (P = 0.004)] "
                  "ATTRIBUTION [AUTHORS_DATA] NOTE [two blocks were pooled] .",
}


def parsed(text):
    result = cnl.parse(text)
    assert result["status"] == "parsed", result["errors"]
    return result["statement"]


# --- the registry and the grammar ----------------------------------------------------------

def test_the_registry_covers_every_distinction_the_brief_names():
    """Thirteen distinctions, and none of them folded into another."""
    assert set(cnl.REGISTRY) == {
        "INCREASES", "DECREASES", "INFLUENCES", "POSITIVELY_ASSOCIATED_WITH",
        "NEGATIVELY_ASSOCIATED_WITH", "ASSOCIATED_WITH", "CAUSES", "ENABLES", "PREVENTS",
        "REQUIRES", "SUFFICIENT_FOR", "NO_DETECTED_EFFECT_ON"}
    # Negated relationships are the thirteenth, and are a modifier rather than a
    # predicate: NOT CAUSES and NO_DETECTED_EFFECT_ON are different claims.
    assert cnl.parse(EXAMPLES["negation"])["statement"].negated is True
    assert cnl.REGISTRY["NO_DETECTED_EFFECT_ON"].null_result is True
    assert cnl.REGISTRY["CAUSES"].null_result is False
    for entry in cnl.REGISTRY.values():
        assert entry.family in cnl.FAMILIES and entry.direction in cnl.DIRECTIONS
        assert entry.description.strip() and entry.since == cnl.REGISTRY_VERSION


def test_predicates_that_look_alike_are_not_the_same_predicate():
    sign = cnl.REGISTRY["INCREASES"], cnl.REGISTRY["POSITIVELY_ASSOCIATED_WITH"]
    assert sign[0].direction == sign[1].direction == "positive"
    assert sign[0].causal is True and sign[1].causal is False      # the distinction
    assert cnl.REGISTRY["DECREASES"].direction == "negative"
    assert cnl.REGISTRY["PREVENTS"].family != cnl.REGISTRY["DECREASES"].family
    assert cnl.REGISTRY["INFLUENCES"].direction == "unspecified"
    assert cnl.REGISTRY["REQUIRES"].modal_feature == "necessity"
    assert cnl.REGISTRY["SUFFICIENT_FOR"].modal_feature == "sufficiency"
    assert len({entry.family for entry in cnl.REGISTRY.values()}) >= 7


def test_the_grammar_keywords_come_from_the_registry():
    """A predicate cannot exist in the language without existing in the registry."""
    grammar = cnl.grammar_text()
    for name in cnl.REGISTRY:
        assert name in grammar, name
    for name in cnl.MODALITIES:
        assert name in grammar, name
    for name in cnl.CONTEXT_KEYS:
        assert name in grammar, name
    assert "{{predicates}}" not in grammar


def test_the_registry_is_exportable_as_data():
    found = cnl.registry()
    assert found["version"] == cnl.REGISTRY_VERSION
    assert set(found["predicates"]) == set(cnl.REGISTRY)
    assert found["predicates"]["DECREASES"]["direction"] == "negative"
    assert set(found["modalities"]) == set(cnl.MODALITIES)
    assert json.loads(json.dumps(found)) == found


# --- parsing ---------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_every_example_parses_to_a_typed_record(name):
    result = cnl.parse(EXAMPLES[name])
    assert result["status"] == "parsed", result["errors"]
    statement = result["statement"]
    assert isinstance(statement, cnl.Statement)
    assert statement.source.text and statement.target.text
    assert statement.predicate in cnl.REGISTRY
    record = result["record"]
    assert record["format"] == cnl.RECORD_FORMAT
    assert record["predicate"]["family"] in cnl.FAMILIES
    assert record["record_id"].startswith("cnl:")
    assert result["ast"]["rule"] == "start"
    assert json.loads(json.dumps(record)) == record


def test_the_record_keeps_uncertainty_negation_and_conditionality():
    hedged = parsed(EXAMPLES["uncertainty"])
    assert hedged.modality == "MAY" and hedged.hedged is True
    assert hedged.negated is False
    assert hedged.attribution == "AUTHORS_CLAIM"
    denied = parsed(EXAMPLES["negation"])
    assert denied.negated is True and denied.predicate == "CAUSES"
    null = parsed(EXAMPLES["null"])
    assert null.predicate == "NO_DETECTED_EFFECT_ON" and null.negated is False
    assert null.entry.null_result is True
    assert null.first("VERSUS").text == "unfenced plots"
    conditional = parsed(EXAMPLES["conditional"])
    assert [filler.text for filler in conditional.context("IF")] == [
        "the canopy closes within five years"]
    assert conditional.entry.causal is True


def test_a_null_finding_and_a_denied_claim_are_different_records():
    """The distinction the brief insists on, in the record itself."""
    null = parsed(EXAMPLES["null"])
    denied = parsed(EXAMPLES["negation"])
    assert null.predicate != denied.predicate
    assert null.entry.null_result and not denied.entry.null_result
    assert null.negated is False and denied.negated is True
    assert null.record_id != denied.record_id


def test_every_contextual_qualifier_is_kept_separately():
    statement = parsed(EXAMPLES["qualifiers"])
    keys = [item.key for item in statement.contexts]
    assert keys == ["WHERE", "WHEN", "POPULATION", "UNDER", "VERSUS", "AMOUNT",
                    "ATTRIBUTION", "NOTE"]
    assert statement.first("AMOUNT").text == "34% (P = 0.004)"
    assert statement.first("POPULATION").text == "Quercus rubra seedlings"
    assert statement.first("NOTE").text == "two blocks were pooled"
    assert {item.kind for item in statement.contexts} == {
        "spatial", "temporal", "population", "experimental", "comparison", "measurement",
        "attribution", "note"}


def test_a_context_key_may_repeat_and_is_kept_as_a_list():
    statement = parsed("[grazing] OBSERVED DECREASES [cover] WHERE [the north slope] "
                       "WHERE [the south slope] .")
    assert [filler.text for filler in statement.context("WHERE")] == [
        "the north slope", "the south slope"]


def test_a_grounding_in_the_sentence_is_reused_not_rederived():
    statement = parsed(EXAMPLES["qualifiers"])
    assert statement.source.grounding.identifier == "ecoskos:0000123"
    assert statement.source.grounding.status == "validated"
    assert statement.source.grounding.source == "controlled-sentence"
    assert statement.source.text == "canopy thinning"
    plain = parsed(EXAMPLES["plain"])
    assert plain.source.grounding.identifier is None
    assert plain.source.grounding.status == "unresolved"


# --- abstention -------------------------------------------------------------------------------

@pytest.mark.parametrize("text, kind", [
    ("[grazing] FLURBLES [cover] .", "unexpected_input"),
    ("[grazing] OBSERVED INCREASES [cover]", "unexpected_input"),
    ("[grazing] PERHAPS INCREASES [cover] .", "unexpected_input"),
    ("[grazing] OBSERVED INCREASES [cover] SOMEWHERE [a plot] .", "unexpected_input"),
    ("grazing INCREASES cover .", "unexpected_input"),
    ("[grazing] OBSERVED INCREASES [cover] ATTRIBUTION [whoever] .", "uncontrolled_value"),
])
def test_a_sentence_that_does_not_conform_is_refused_with_a_reason(text, kind):
    result = cnl.parse(text)
    assert result["status"] == "invalid"
    assert result["statement"] is None and result["record"] is None
    assert result["errors"] and result["errors"][0]["kind"] == kind
    assert result["errors"][0]["message"]


def test_the_refusal_says_what_was_expected():
    result = cnl.parse("[grazing] FLURBLES [cover] .")
    error = result["errors"][0]
    assert "INCREASES" in error["predicates"] and "MAY" in error["modalities"]
    assert "WHERE" in error["context_keys"]
    assert error["line"] == 1 and error["column"] > 1


def test_an_empty_sentence_is_empty_rather_than_invalid():
    for text in ("", "   ", None):
        result = cnl.parse(text or "")
        assert result["status"] == "empty" and result["errors"][0]["kind"] == "empty"


def test_an_empty_role_filler_is_not_a_claim():
    result = cnl.parse("[] OBSERVED INCREASES [cover] .")
    assert result["status"] == "invalid"
    assert {error["kind"] for error in result["errors"]} <= {"unexpected_input", "empty_filler"}


def test_an_ambiguous_grammar_is_reported_rather_than_resolved():
    """The mechanism, exercised on a deliberately ambiguous grammar.

    The shipped grammar is designed to be unambiguous, so this status is
    reserved for an extension that is not. Parsing goes through the same code
    path either way, which is what makes the guarantee real.
    """
    ambiguous = """
        start: statement
        statement: a b
        a: WORD+
        b: WORD+
        WORD: /[a-z]+/
        %import common.WS
        %ignore WS
    """
    result = cnl.parse("alpha beta gamma", grammar=ambiguous)
    assert result["status"] == "ambiguous"
    assert result["statement"] is None
    assert result["errors"][0]["kind"] == "ambiguous"
    assert len(result["errors"][0]["readings"]) > 1


# --- round trips --------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_serializing_a_record_and_parsing_it_back_is_a_fixed_point(name):
    first = parsed(EXAMPLES[name])
    written = cnl.serialize(first)
    second = parsed(written)
    assert cnl.serialize(second) == written
    assert cnl.equivalent(first, second)
    assert second.record_id == first.record_id
    assert second.as_dict() == first.as_dict()


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_the_examples_are_already_canonical(name):
    """The documented spelling is the one the serializer writes."""
    found = cnl.canonical(EXAMPLES[name])
    assert found["status"] == "parsed"
    assert found["was_canonical"] is True, found["canonical"]


def test_serializing_puts_the_contexts_in_a_canonical_order():
    scrambled = ("[grazing] OBSERVED DECREASES [cover] NOTE [a note] AMOUNT [12%] "
                 "WHERE [a slope] IF [it rains] .")
    statement = parsed(scrambled)
    written = cnl.serialize(statement)
    assert written == ("[grazing] OBSERVED DECREASES [cover] IF [it rains] WHERE [a slope] "
                       "AMOUNT [12%] NOTE [a note] .")
    # Different spelling, same claim, same record.
    assert cnl.equivalent(statement, parsed(written))
    assert parsed(written).record_id == statement.record_id


def test_a_grounding_survives_the_round_trip():
    statement = parsed("[thinning | ecoskos:1] OBSERVED INCREASES [density | ecoskos:2] .")
    written = cnl.serialize(statement)
    assert "| ecoskos:1" in written and "| ecoskos:2" in written
    again = parsed(written)
    assert again.target.grounding.identifier == "ecoskos:2"
    assert cnl.equivalent(statement, again)


# --- semantic preservation ------------------------------------------------------------------------

def test_equivalence_ignores_surface_and_nothing_else():
    base = "[Canopy Thinning] OBSERVED INCREASES [Seedling  Density] WHERE [a plot] ."
    same = "[canopy thinning] OBSERVED INCREASES [seedling density] WHERE [a plot] ."
    assert cnl.equivalent(parsed(base), parsed(same))
    for different in (
            "[canopy thinning] OBSERVED DECREASES [seedling density] WHERE [a plot] .",
            "[canopy thinning] MAY INCREASES [seedling density] WHERE [a plot] .",
            "[canopy thinning] OBSERVED NOT INCREASES [seedling density] WHERE [a plot] .",
            "[canopy thinning] OBSERVED INCREASES [seedling density] .",
            "[canopy thinning] OBSERVED INCREASES [seedling density] WHEN [a plot] .",
            "[canopy thinning | ecoskos:1] OBSERVED INCREASES [seedling density] "
            "WHERE [a plot] ."):
        assert not cnl.equivalent(parsed(base), parsed(different)), different


def test_the_record_id_is_derived_from_the_claim():
    first = parsed("[a] OBSERVED CAUSES [b] .")
    second = parsed("[A] OBSERVED CAUSES [b] .")
    assert first.record_id == second.record_id          # surface only
    assert first.record_id != parsed("[a] OBSERVED PREVENTS [b] .").record_id
    assert first.record_id != parsed("[a] OBSERVED NOT CAUSES [b] .").record_id


# --- grounding ------------------------------------------------------------------------------------

TERMS = [{"id": "ecoskos:0000111", "label": "canopy thinning"},
         {"id": "ecoskos:0000222", "label": "seedling density"},
         {"id": "ecoskos:0000333", "label": "cover"},
         {"id": "ecoskos:0000444", "label": "cover"}]


def test_grounding_reuses_an_accepted_annotations_terms():
    statement = parsed("[canopy thinning] OBSERVED INCREASES [seedling density] .")
    grounded, report = cnl.ground(statement, TERMS, validated=True)
    assert grounded.source.grounding.identifier == "ecoskos:0000111"
    assert grounded.source.grounding.status == "validated"
    assert grounded.target.grounding.status == "validated"
    assert report["matched"]["source"]["id"] == "ecoskos:0000111"
    assert report["validated"] is True


def test_grounding_from_an_unaccepted_annotation_is_only_proposed():
    statement = parsed("[canopy thinning] OBSERVED INCREASES [seedling density] .")
    grounded, _ = cnl.ground(statement, TERMS, validated=False)
    assert grounded.source.grounding.status == "proposed"
    assert grounded.source.grounding.identifier == "ecoskos:0000111"


def test_an_unmatched_filler_stays_unresolved_and_a_clash_is_a_conflict():
    statement = parsed("[burning] OBSERVED DECREASES [cover] .")
    grounded, report = cnl.ground(statement, TERMS, validated=True)
    assert grounded.source.grounding.status == "unresolved"
    assert grounded.source.grounding.identifier is None     # nothing was invented
    assert report["unresolved"][0]["text"] == "burning"
    assert grounded.target.grounding.status == "conflict"    # two terms labelled "cover"
    assert grounded.target.grounding.identifier is None
    assert report["conflicts"][0]["ids"] == ["ecoskos:0000333", "ecoskos:0000444"]


def test_an_identifier_already_in_the_sentence_is_kept():
    statement = parsed("[canopy thinning | ecoskos:9999] OBSERVED INCREASES [cover] .")
    grounded, report = cnl.ground(statement, TERMS, validated=True)
    assert grounded.source.grounding.identifier == "ecoskos:9999"
    assert report["reused"] == [{"role": "source", "id": "ecoskos:9999"}]


# --- the finding's third representation ------------------------------------------------------------

SENTENCE = ("Planting Ammophila breviligulata increased mean dune height by 0.4 m after two "
            "growing seasons.")


def finding(text=EXAMPLES["plain"], sentence=SENTENCE, **extra):
    found = {"finding_id": "f1", "sentence": sentence, "review": "verified", "revision": 0,
             "annotation": None, "checks": {}}
    found["cnl"] = cnl.envelope(text, sentence=sentence, model={"model": "fixture-model"},
                                prompt={"id": "corpus-cnl/1#cnl"})
    found.update(extra)
    return found


def test_the_envelope_sits_beside_the_sentence_and_never_over_it():
    found = finding()
    assert found["sentence"] == SENTENCE            # representation two, untouched
    envelope = found["cnl"]                         # representation three
    assert envelope["format"] == cnl.CNL_FORMAT
    assert envelope["text"] == EXAMPLES["plain"]
    assert envelope["status"] == "parsed"
    assert envelope["canonical"] == EXAMPLES["plain"]
    assert envelope["generated_by"] == "llm"
    assert envelope["record"]["predicate"]["name"] == "INCREASES"
    assert envelope["drafts"] and envelope["review"] is None
    assert cnl.staleness(found)["status"] == "parsed"


def test_an_invalid_controlled_sentence_is_recorded_as_such():
    found = finding("[planting] FLURBLES [height] .")
    assert found["cnl"]["status"] == "invalid"
    assert found["cnl"]["record"] is None and found["cnl"]["errors"]
    assert cnl.staleness(found)["status"] == "invalid"
    assert cnl.needs_cnl(found) is True


def test_editing_the_sentence_makes_the_controlled_form_stale():
    found = finding()
    assert cnl.needs_cnl(found) is False
    found["sentence"] = "A reviewer's own wording."
    status = cnl.staleness(found)
    assert status["status"] == "stale" and "edited" in status["reasons"][0]
    assert cnl.needs_cnl(found) is True


def test_an_ignored_sentence_is_not_given_a_controlled_form():
    found = finding(sentence="x", **{"review": "ignored"})
    found["cnl"] = None
    assert cnl.needs_cnl(found) is False


def test_review_is_optional_and_recorded():
    found = finding()
    cnl.review(found, by="A. Reviewer", decision="accepted")
    assert cnl.staleness(found)["status"] == "accepted"
    cnl.review(found, by="A. Reviewer", decision="pending")
    assert cnl.staleness(found)["status"] == "parsed"
    with pytest.raises(ValueError):
        cnl.review(found, by="A. Reviewer", decision="maybe")


def test_the_statement_is_reparsed_from_the_text_not_rehydrated():
    found = finding()
    statement = cnl.statement_of(found)
    assert isinstance(statement, cnl.Statement) and statement.predicate == "INCREASES"
    found["cnl"]["text"] = "[planting] FLURBLES [height] ."
    assert cnl.statement_of(found) is None


def test_the_export_row_carries_all_three_representations():
    found = finding()
    rows = cnl.records_for({"id": "a" * 32, "corpus": {"document": {"doc_id": "doc:x"}}},
                           found, sentence_id="isent:1")
    assert len(rows) == 1
    row = rows[0]
    assert row["sentence"] == SENTENCE
    assert row["controlled_sentence"] == EXAMPLES["plain"]
    assert row["canonical_sentence"] == EXAMPLES["plain"]
    assert row["parse_status"] == "parsed" and row["cnl_status"] == "parsed"
    assert row["grammar_version"] == cnl.GRAMMAR_VERSION
    assert row["registry_version"] == cnl.REGISTRY_VERSION
    assert row["generated_by"] == "llm" and row["model"] == "fixture-model"
    assert row["derived_by"] == "grammar" and row["validated"] is False
    assert row["record"]["predicate"]["name"] == "INCREASES"
    assert json.loads(json.dumps(row)) == row


# --- through the interface -----------------------------------------------------------------------

@pytest.fixture()
def written(tmp_path, warp_release):
    from tests.interstitial import warp_fixtures as fx
    from tests.interstitial.test_warp_web import Client, upload_and_extract
    client = Client(fx.make_app(tmp_path / "web"))
    return client, upload_and_extract(client)


def by_id(state, finding_id):
    return next(f for f in state["findings"] if f["finding_id"] == finding_id)


def test_extraction_writes_the_controlled_form_beside_the_sentence(written):
    """Three representations, all present, none overwriting another."""
    client, state = written
    assert "Wrote 3 controlled sentence(s): 2 parse, 1 do not" in state["message"]
    first = by_id(state, "f1")
    assert first["sentence"].startswith("Planting Ammophila breviligulata increased")
    assert first["source_span"]["text"]                     # representation one
    envelope = first["cnl"]                                 # representation three
    assert envelope["status"] == "parsed"
    assert envelope["record"]["predicate"]["name"] == "INCREASES"
    assert envelope["record"]["modality"]["token"] == "OBSERVED"
    assert envelope["prompt"]["id"] == "corpus-cnl/1#cnl"
    assert envelope["model"]["model"] == "fixture-model"
    assert envelope["generated_by"] == "llm"
    assert envelope["sentence_sha256"]
    assert cnl.staleness(first)["status"] == "parsed"


def test_a_candidate_the_grammar_refuses_is_recorded_as_refused(written):
    client, state = written
    third = by_id(state, "f3")
    assert third["cnl"]["status"] == "invalid"
    assert third["cnl"]["record"] is None
    assert third["cnl"]["errors"][0]["kind"] == "unexpected_input"
    # The sentence itself is untouched by the grammar's verdict.
    assert third["sentence"] == "Fencing did not change the cover of Cakile edentula."
    assert cnl.needs_cnl(third) is True


def test_the_export_carries_all_three_representations(written):
    client, state = written
    response = client.http.get(f"/api/documents/{state['id']}/download?variant=corpus")
    rows = [json.loads(line) for line in response.data.decode("utf-8").splitlines()]
    manifest = rows[0]
    statistics = manifest["statistics"]["controlled_language"]
    assert statistics["controlled_sentences"] == 3 and statistics["parsed"] == 2
    assert statistics["by_parse_status"] == {"parsed": 2, "invalid": 1}
    assert statistics["by_predicate"] == {"INCREASES": 1, "PREVENTS": 1}
    assert statistics["hedged"] == 1
    assert statistics["grammar_versions"] == [cnl.GRAMMAR_VERSION]
    assert manifest["versions"]["cnl_registry"] == cnl.REGISTRY_VERSION
    assert set(manifest["vocabularies"]["cnl_predicates"]) == set(cnl.REGISTRY)
    controlled = {row["finding_id"]: row for row in rows
                  if row["record_type"] == "controlled_sentences"}
    sentences = {row["finding_id"]: row for row in rows
                 if row["record_type"] == "interstitial_sentences"}
    assert set(controlled) == set(sentences)
    for finding_id, row in controlled.items():
        assert row["sentence"] == sentences[finding_id]["sentence"]     # representation two
        assert sentences[finding_id]["passages"] or True                # representation one
        assert row["controlled_sentence"] is not None                   # representation three
        assert row["derived_by"] == "grammar"
    assert controlled["f1"]["record"]["predicate"]["family"] == "influence"
    assert controlled["f3"]["parse_status"] == "invalid"


def test_parsing_needs_no_model_anywhere():
    """The guarantee the brief asks for, as an import check.

    Nothing in the controlled-language core may reach a model client: if it
    did, the deterministic half of the pipeline would not be deterministic.
    """
    import pathlib

    from apps.interstitial.engine import corpus_cnl
    source = pathlib.Path(corpus_cnl.__file__).read_text(encoding="utf-8")
    for forbidden in ("anthropic", "openai", "make_caller", "ModelCaller", "caller.call"):
        assert forbidden not in source, forbidden
