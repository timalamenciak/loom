"""Linguistic analysis: what the parser recorded, cached, and did not claim.

Two halves. The first runs against `warp_fixtures.FixtureParser` - mechanics
only, no install needed - and checks every field, the cache, the join onto
semantic roles and the export. The second runs against this workstation's real
spaCy pipeline on ecological prose, and is skipped where it is not installed.

Two tests there are marked `xfail`: they assert the *correct* analysis of a
binomial and of a terse gerund-subject sentence, which `en_core_web_sm` gets
wrong. With the small model they report as expected failures, which is what
`corpus_parse.LIMITATIONS` says; with a larger model they pass. Either way the
limitation is in the suite rather than only in prose.
"""
from __future__ import annotations

import json

import pytest

from apps.interstitial.engine import corpus
from apps.interstitial.engine import corpus_align as ca
from apps.interstitial.engine import corpus_parse as cp
from apps.interstitial.engine import corpus_text as ct
from tests.interstitial import warp_fixtures as fx
from tests.interstitial.test_corpus_align import (
    ARTICLE,
    INCREASE,
    align_one,
    state_for,
    write_paper,
)

TOKEN_FIELDS = ("text", "start", "end", "lemma", "pos", "tag", "dep", "head", "morph",
                "sentence_id", "entity")
SENTENCE_FIELDS = ("dependency_tree", "root", "voice", "subjects", "objects", "negation",
                   "modals", "conjunctions", "coordinated_clauses", "conditionals",
                   "comparatives", "noun_phrases", "predicate_arguments")


@pytest.fixture()
def parser():
    return fx.FixtureParser()


@pytest.fixture()
def paper(tmp_path, parser):
    directory = write_paper(tmp_path / "oaks")
    state = state_for(directory)
    cp.analyse_paper(parser, state, directory)
    return state, directory


def by_id(state, finding_id):
    return next(f for f in state["findings"] if f["finding_id"] == finding_id)


# --- provenance ----------------------------------------------------------------------------

def test_the_provenance_names_everything_that_decides_an_analysis(parser):
    provenance = parser.provenance()
    for field in ("parser", "library_version", "model", "model_version", "lang", "pipeline",
                  "disabled", "label_scheme", "analysis_version"):
        assert field in provenance, field
    assert provenance["analysis_version"] == cp.PARSE_VERSION


def test_the_parser_key_changes_only_with_the_parser(parser):
    first = cp.parser_key(parser.provenance())
    assert first == cp.parser_key(parser.provenance())
    assert first != cp.parser_key(fx.FixtureParser(version="2").provenance())
    assert first != cp.parser_key(fx.FixtureParser(model="other-en").provenance())


def test_an_unavailable_parser_is_reported_with_the_command_that_fixes_it(tmp_path):
    class Missing:
        def provenance(self):
            raise cp.ParserUnavailable("spaCy is not installed. Install it with "
                                       "`pip install spacy`.")

    directory = write_paper(tmp_path / "oaks")
    state = state_for(directory)
    summary = cp.analyse_paper(Missing(), state, directory)
    assert summary["available"] is False
    assert "pip install spacy" in summary["error"]
    assert cp.summary_of(state) is None          # nothing half-written on the paper


def test_an_unknown_parser_is_refused_rather_than_guessed():
    with pytest.raises(cp.ParserUnavailable, match="no adapter"):
        cp.make_parser("magic")


# --- tokens --------------------------------------------------------------------------------

def test_every_token_carries_every_field_the_corpus_records(parser):
    analysis = parser.analyse(INCREASE, unit_id="sentence:f1")
    assert analysis["tokens"]
    for token in analysis["tokens"]:
        for field in TOKEN_FIELDS:
            assert field in token, field
        assert INCREASE[token["start"]:token["end"]] == token["text"]
        assert isinstance(token["morph"], dict)
        assert token["sentence_id"].startswith("sentence:f1#s")
        assert token["entity"] is None or set(token["entity"]) >= {"type", "iob"}
    assert analysis["derived_by"] == "parser" and analysis["validated"] is False
    assert analysis["text_sha256"] == ct.text_sha256(INCREASE)


def test_offsets_are_shifted_so_a_passage_token_carries_document_offsets(parser):
    text = ct.canonicalize(ARTICLE)
    at = text.index("Seedling density was not affected")
    piece = text[at:at + 40]
    analysis = parser.analyse(piece, offset=at, unit_id="passage")
    for token in analysis["tokens"]:
        assert text[token["start"]:token["end"]] == token["text"]
    assert analysis["offset"] == at
    assert analysis["sentences"][0]["start"] == at


def test_the_analysis_carries_the_parsers_limitations(parser):
    analysis = parser.analyse(INCREASE, unit_id="x")
    assert analysis["limitations"]


def test_the_documented_limitations_are_in_the_code_and_the_documentation():
    """The requirement is that the limits are written down, so that is tested."""
    assert len(cp.LIMITATIONS) >= 8
    from apps.interstitial.engine import paths
    doc = (paths.LOOM_ROOT / "docs" / "interstitial"
           / "PARSING.md").read_text(encoding="utf-8").lower()
    joined = " ".join(cp.LIMITATIONS).lower()
    for topic in ("binomial nomenclature", "named entities are unreliable",
                  "converted markdown", "label sets differ", "heuristic",
                  "no coreference resolution", "out-of-vocabulary"):
        assert topic in doc, topic
    for topic in ("binomial nomenclature", "coreference", "label sets differ",
                  "heuristic", "markdown"):
        assert topic in joined, topic


# --- sentences -----------------------------------------------------------------------------

def test_every_sentence_field_the_corpus_records_is_present(parser):
    analysis = parser.analyse(INCREASE, unit_id="sentence:f1")
    sentence = analysis["sentences"][0]
    for field in SENTENCE_FIELDS:
        assert field in sentence, field
    assert sentence["root"]["pos"] in ("VERB", "NOUN", "PROPN", "AUX", "ADJ")
    assert sentence["derived_by"] == "parser" and sentence["validated"] is False
    assert {token["i"] for token in analysis["tokens"]} == set(sentence["tokens"])


def test_voice_negation_and_modals_are_read_off_the_parse(parser):
    passive = parser.analyse("Seedling density was not affected by thinning.", unit_id="x")
    sentence = passive["sentences"][0]
    assert sentence["voice"] == "passive"
    assert [token["text"] for token in sentence["negation"]] == ["not"]
    assert sentence["negation"][0]["scope_head_text"]
    assert any(subject["passive"] for subject in sentence["subjects"])
    active = parser.analyse(INCREASE, unit_id="x")["sentences"][0]
    assert active["voice"] == "active" and active["negation"] == []
    hedged = parser.analyse("Fencing may limit browsing.", unit_id="x")["sentences"][0]
    assert [modal["lemma"] for modal in hedged["modals"]] == ["may"]


def test_predicate_arguments_carry_the_arc_and_its_reliability(parser):
    analysis = parser.analyse(INCREASE, unit_id="x")
    structures = analysis["sentences"][0]["predicate_arguments"]
    assert structures
    first = structures[0]
    assert first["predicate_lemma"] and first["voice"] in ("active", "passive")
    assert first["derived_by"] == "parser" and first["validated"] is False
    for argument in first["arguments"]:
        assert argument["role"] in {role for role, _ in cp.ARGUMENT_ROLES.values()}
        assert argument["reliability"] in ("high", "medium", "low")
        assert argument["dep"] and argument["tokens"]


# --- the cache -----------------------------------------------------------------------------

def test_the_cache_is_keyed_by_the_text_and_the_parser(tmp_path, parser):
    directory = tmp_path / "paper"
    directory.mkdir()
    first = cp.analyse_text(parser, directory, INCREASE, kind="sentence", unit_id="x")
    assert first["cache"]["hit"] is False
    assert cp.cache_path(directory, first["cache"]["key"], "sentence").is_file()
    second = cp.analyse_text(parser, directory, INCREASE, kind="sentence", unit_id="x")
    assert second["cache"]["hit"] is True and second["cache"]["key"] == first["cache"]["key"]
    # A different text, or a different parser, is a different analysis.
    other = cp.analyse_text(parser, directory, "Another sentence entirely.", kind="sentence")
    assert other["cache"]["key"] != first["cache"]["key"] and other["cache"]["hit"] is False
    upgraded = cp.analyse_text(fx.FixtureParser(version="2"), directory, INCREASE,
                               kind="sentence", unit_id="x")
    assert upgraded["cache"]["hit"] is False
    assert upgraded["cache"]["key"] != first["cache"]["key"]
    assert first["cache"]["key"] == cp.cache_key(INCREASE, parser.provenance())


def test_refresh_reparses_and_a_damaged_cache_is_a_miss(tmp_path, parser):
    directory = tmp_path / "paper"
    directory.mkdir()
    first = cp.analyse_text(parser, directory, INCREASE, kind="sentence", unit_id="x")
    again = cp.analyse_text(parser, directory, INCREASE, kind="sentence", unit_id="x",
                            refresh=True)
    assert again["cache"]["hit"] is False
    path = cp.cache_path(directory, first["cache"]["key"], "sentence")
    path.write_text("{not json", encoding="utf-8")
    recovered = cp.analyse_text(parser, directory, INCREASE, kind="sentence", unit_id="x")
    assert recovered["cache"]["hit"] is False and recovered["tokens"]
    assert json.loads(path.read_text(encoding="utf-8"))["tokens"]


# --- a paper -------------------------------------------------------------------------------

def test_the_paper_summary_says_what_was_analysed_with_what(paper, parser):
    state, directory = paper
    summary = cp.summary_of(state)
    assert summary["format"] == cp.SUMMARY_FORMAT and summary["version"] == cp.PARSE_VERSION
    assert summary["provenance"]["model"] == parser.model
    assert summary["parser_key"] == cp.parser_key(parser.provenance())
    assert summary["document"]["tokens"] > 50 and summary["document"]["sentences"] >= 1
    assert summary["sentences"]["count"] == len(state["findings"])
    assert set(summary["sentences"]["cache_keys"]) == {"f1", "f2", "f3", "f4"}
    assert summary["derived_by"] == "parser" and summary["validated"] is False
    assert summary["text_sha256"] == state["corpus"]["document"]["text"]["sha256"]
    # The analyses themselves are not in the paper: they are recomputable, so
    # the summary carries counts and cache keys and no token ever reaches it.
    assert isinstance(summary["document"]["tokens"], int)
    assert "tokens" not in json.dumps(summary["sentences"])
    assert "corpus-token/1" not in json.dumps(summary)


def test_the_analyses_are_read_back_from_the_cache(paper):
    state, directory = paper
    document = cp.load_document_analysis(state, directory)
    text = corpus.read_canonical(directory, state)
    assert document and document["tokens"]
    assert all(text[token["start"]:token["end"]] == token["text"]
               for token in document["tokens"])
    sentence = cp.load_sentence_analysis(state, directory, "f1")
    assert sentence["text_sha256"] == ct.text_sha256(by_id(state, "f1")["sentence"])
    assert cp.load_sentence_analysis(state, directory, "nope") is None


def test_a_second_run_is_all_cache_hits(paper, parser):
    state, directory = paper
    again = cp.analyse_paper(parser, state, directory)
    assert again["document"]["cache_hit"] is True
    assert again["sentences"]["cache_hits"] == len(state["findings"])


def test_only_the_named_findings_are_analysed(tmp_path, parser):
    directory = write_paper(tmp_path / "oaks")
    state = state_for(directory)
    summary = cp.analyse_paper(parser, state, directory, findings=["f2"])
    assert set(summary["sentences"]["cache_keys"]) == {"f2"}


def test_a_paper_with_no_converted_text_is_reported_not_crashed(tmp_path, parser):
    directory = tmp_path / "bare"
    directory.mkdir()
    state = state_for(write_paper(tmp_path / "oaks"))
    state["converted_with"] = None
    summary = cp.analyse_paper(parser, state, directory)
    assert "nothing to parse" in summary["error"]


def test_the_summary_round_trips_through_json(paper):
    state, directory = paper
    from apps.interstitial.engine import review_state as rs
    reloaded = rs.upgrade(json.loads(json.dumps(state)))
    assert cp.summary_of(reloaded) == cp.summary_of(state)
    assert cp.load_document_analysis(reloaded, directory)["tokens"]


# --- reading a span out of an analysis -------------------------------------------------------

def test_tokens_are_found_by_character_range(paper):
    state, directory = paper
    analysis = cp.load_sentence_analysis(state, directory, "f1")
    sentence = by_id(state, "f1")["sentence"]
    at = sentence.index("Quercus")
    tokens = cp.tokens_in(analysis, at, at + len("Quercus rubra"))
    assert [token["text"] for token in tokens] == ["Quercus", "rubra"]
    assert cp.tokens_in(analysis, None, None) == []
    heads = cp.heads_of(analysis, tokens)
    assert heads and all(head in tokens for head in heads)
    assert cp.subtree_of(analysis, heads[0]["i"])
    assert cp.sentence_for(analysis, tokens[0])["sentence_id"] == tokens[0]["sentence_id"]


def test_a_passage_view_keeps_the_documents_own_offsets(paper):
    state, directory = paper
    document = cp.load_document_analysis(state, directory)
    text = corpus.read_canonical(directory, state)
    passage = next(iter(state["corpus"]["passages"].values()))
    view = cp.passage_view(document, passage)
    assert view["unit"] == "source_passage" and view["passage_id"] == passage["passage_id"]
    assert view["tokens"] and view["sentences"]
    for token in view["tokens"]:
        assert text[token["start"]:token["end"]] == token["text"]
        assert passage["start"] <= token["end"] and token["start"] <= passage["end"]
    assert view["derived_by"] == "parser" and view["validated"] is False


def test_span_syntax_without_a_parse_says_so(paper):
    assert cp.span_syntax(None, 0, 10) == {"tokens": [], "heads": [], "subtrees": [],
                                           "available": False}


# --- the join onto the semantic layer --------------------------------------------------------

def aligned(state, directory, finding_id="f1"):
    structure = corpus.load_structure(directory, state)
    finding = by_id(state, finding_id)
    records = [
        align_one(state, structure, finding, role="source_entity",
                  source_quotations=["Canopy thinning"], sentence_quotations=["Canopy thinning"],
                  operations=["COPY"]),
        align_one(state, structure, finding, role="target_entity",
                  source_quotations=["Quercus rubra seedling density"],
                  sentence_quotations=["Quercus rubra seedling density"], operations=["COPY"]),
        align_one(state, structure, finding, role="predicate",
                  source_quotations=["increased"], sentence_quotations=["increased"],
                  operations=["COPY"]),
    ]
    finding["alignments"] = ca.envelope(state, finding, records)
    return finding, records


def test_each_semantic_role_is_mapped_onto_tokens_and_subtrees(paper):
    state, directory = paper
    finding, _ = aligned(state, directory)
    syntax = cp.role_syntax(state, directory, finding)
    assert syntax["parse_available"] and syntax["alignments_available"]
    roles = {entry["role"]: entry for entry in syntax["roles"]}
    assert set(roles) == {"source_entity", "target_entity", "predicate"}
    for entry in roles.values():
        assert entry["derived_by"] == "parser+alignment"
        assert entry["validated"] is False        # nobody accepted these alignments
        assert entry["sentence_heads"] and entry["source_heads"]
        assert entry["sentence_syntax"][0]["tokens"]
        assert entry["sentence_syntax"][0]["subtrees"]
    # The predicate's head is the sentence's root verb, by the parse, not by the label.
    analysis = cp.load_sentence_analysis(state, directory, "f1")
    assert roles["predicate"]["sentence_heads"][0]["i"] == analysis["sentences"][0]["root"]["i"]


def test_the_join_reports_an_accepted_alignment_as_validated(paper):
    state, directory = paper
    finding, _ = aligned(state, directory)
    ca.review(finding, by="A. Reviewer", decision="accepted")
    syntax = cp.role_syntax(state, directory, finding)
    assert all(entry["validated"] for entry in syntax["roles"])


def test_a_sentence_with_no_alignment_maps_no_roles(paper):
    state, directory = paper
    syntax = cp.role_syntax(state, directory, by_id(state, "f2"))
    assert syntax["roles"] == [] and syntax["alignments_available"] is False
    assert syntax["parse_available"] is True


# --- export ------------------------------------------------------------------------------------

def test_the_export_carries_each_sentence_and_each_cited_passage(paper):
    state, directory = paper
    records = cp.parse_records(state, directory)
    units = {}
    for record in records:
        units[record["unit"]] = units.get(record["unit"], 0) + 1
    assert units["interstitial_sentence"] == len(state["findings"])
    assert units["source_passage"] >= 1
    text = corpus.read_canonical(directory, state)
    for record in records:
        assert record["provenance"]["analysis_version"] == cp.PARSE_VERSION
        assert record["derived_by"] == "parser" and record["validated"] is False
        if record["unit"] != "source_passage":
            continue
        for token in record["tokens"]:
            assert text[token["start"]:token["end"]] == token["text"]
    sentences = [record for record in records if record["unit"] == "interstitial_sentence"]
    assert all(record["sentence_id"].startswith("isent:") for record in sentences)
    assert {record["finding_id"] for record in sentences} == {"f1", "f2", "f3", "f4"}


def test_a_paper_that_was_never_parsed_exports_nothing(tmp_path):
    directory = write_paper(tmp_path / "oaks")
    state = state_for(directory)
    assert cp.parse_records(state, directory) == []


# --- the real parser ----------------------------------------------------------------------------

ECOLOGY = {
    "passive": "Seedling density was not affected by canopy thinning in the third year.",
    "modal": "Browsing by deer may have limited the seedling response at the site.",
    "conditional": "If grazing is excluded, shrub cover increases within three seasons.",
    "comparative": "Seedling density was higher in the thinned plots than in the controls.",
    "coordination": "Thinning increased seedling density and reduced shrub cover.",
    "active": "The grazing treatment increased plant diversity.",
}
COMPLEX = ("In a field additive-series experiment in a degraded woodlot near Waterloo, "
           "Ontario, initial densities of as little as 5 ramets per square metre suppressed "
           "the invader, as shown by multivariate repeated-measures analysis of variance "
           "(P = 0.004), although the effect was not detectable in the third year.")


def test_the_real_parser_reports_its_model_and_label_scheme(spacy_parser):
    provenance = spacy_parser.provenance()
    assert provenance["parser"] == "spacy" and provenance["library_version"]
    assert provenance["model_version"] and provenance["lang"] == "en"
    assert provenance["label_scheme"] in ("clearnlp", "universal-dependencies")
    assert "parser" in provenance["pipeline"]


def test_the_real_parser_finds_the_constructions_this_layer_records(spacy_parser):
    found = {name: spacy_parser.analyse(text, unit_id=name)["sentences"][0]
             for name, text in ECOLOGY.items()}
    assert found["passive"]["voice"] == "passive"
    assert found["passive"]["voice_evidence"]
    assert any(token["text"] == "not" for token in found["passive"]["negation"])
    assert found["active"]["voice"] == "active"
    assert "may" in {modal["lemma"] for modal in found["modal"]["modals"]}
    assert found["conditional"]["conditionals"]
    assert found["conditional"]["conditionals"][0]["marker_lemma"] == "if"
    assert found["comparative"]["comparatives"]
    assert found["coordination"]["conjunctions"]
    assert all(sentence["noun_phrases"] for sentence in found.values())
    arguments = found["active"]["predicate_arguments"]
    assert arguments and {argument["role"] for argument in arguments[0]["arguments"]} >= {
        "agent", "patient"}


def test_the_real_parser_handles_complex_scientific_prose(spacy_parser):
    analysis = spacy_parser.analyse(COMPLEX, unit_id="complex")
    assert len(analysis["tokens"]) > 40
    for token in analysis["tokens"]:
        assert COMPLEX[token["start"]:token["end"]] == token["text"]
        assert token["lemma"] and token["pos"] and token["tag"] and token["dep"]
    sentence = analysis["sentences"][0]
    assert sentence["root"]["pos"] in ("VERB", "AUX")
    assert sentence["negation"] and sentence["noun_phrases"]
    assert sentence["predicate_arguments"]
    # A parse this long is a tree: every token's head is a token of the analysis.
    indices = {token["i"] for token in analysis["tokens"]}
    assert all(token["head"] in indices for token in analysis["tokens"])


def test_the_real_parser_caches_by_content(spacy_parser, tmp_path):
    directory = tmp_path / "paper"
    directory.mkdir()
    first = cp.analyse_text(spacy_parser, directory, COMPLEX, kind="sentence", unit_id="x")
    second = cp.analyse_text(spacy_parser, directory, COMPLEX, kind="sentence", unit_id="x")
    assert first["cache"]["hit"] is False and second["cache"]["hit"] is True
    assert second["tokens"] == first["tokens"]


@pytest.mark.xfail(strict=False, reason="en_core_web_sm mis-parses binomial nomenclature "
                                        "(corpus_parse.LIMITATIONS); a larger model does not")
def test_binomial_nomenclature_parses_as_a_nominal(spacy_parser):
    analysis = spacy_parser.analyse("Quercus rubra seedlings were counted in every plot.",
                                    unit_id="taxon")
    taxon = [token for token in analysis["tokens"] if token["text"] in ("Quercus", "rubra")]
    assert len(taxon) == 2
    assert all(token["pos"] in ("NOUN", "PROPN") for token in taxon), \
        [(token["text"], token["pos"]) for token in taxon]


@pytest.mark.xfail(strict=False, reason="en_core_web_sm attaches the verb of a terse "
                                        "gerund-subject sentence as a modifier "
                                        "(corpus_parse.LIMITATIONS)")
def test_a_terse_gerund_subject_sentence_parses_with_the_verb_as_root(spacy_parser):
    analysis = spacy_parser.analyse("Grazing increased plant diversity.", unit_id="terse")
    root = analysis["sentences"][0]["root"]
    assert root["lemma"] == "increase", root


def test_the_same_claim_with_a_determiner_parses_as_a_clause(spacy_parser):
    """The documented workaround for the case above, so the limitation is bounded."""
    analysis = spacy_parser.analyse("The grazing treatment increased plant diversity.",
                                    unit_id="determined")
    sentence = analysis["sentences"][0]
    assert sentence["root"]["lemma"] == "increase"
    assert sentence["voice"] == "active"
    assert sentence["subjects"] and sentence["objects"]
