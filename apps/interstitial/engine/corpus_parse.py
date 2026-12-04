"""Conventional linguistic analysis: what the grammar of these sentences is.

No model, no network, no prompt. A dependency parser reads the article's own
passages and the interstitial sentences written from them, and this module
records what it found: every token with its lemma, part of speech, tag,
dependency relation, head, morphology and entity label, and for every sentence
its dependency tree, root predicate, voice, subject and object candidates,
negation, modals, coordination, conditionals, comparatives, noun phrases and
predicate-argument structures.

The point is recurring structure. "Grazing increased plant diversity" and
"Burning enhanced forb richness" are different sentences, different claims and
different ontology terms, but one grammatical shape; `corpus_patterns.py` turns
that shape into something an extraction rule can be written against, and this
module is what makes the shape visible.

Three rules keep this layer honest:

1. **Derived, never asserted.** Every record here carries
   `derived_by: "parser"` and `validated: false`. A dependency label is a
   general-purpose model's guess about ecological prose, not an annotation a
   person stands behind. The semantic layer (`corpus_align.py`) is where claims
   live, and the two are never mixed: a pattern record says which inputs it
   used, and whether any of them were validated by a human.
2. **Recomputable, so not stored in the paper.** A parse is a pure function of
   the text and the parser version, so `state.json` keeps only a summary - what
   was analysed, with which parser and model version - and the analyses
   themselves live in a content-addressed cache beside the article. Change the
   parser and the cache key changes; nothing goes stale in place.
3. **The parser's limits are written down, not discovered later.** See
   `LIMITATIONS` below and `PARSING.md`. The general-purpose English model
   mis-parses binomial nomenclature and labels ecological terms as
   organisations; that is recorded as a property of the layer rather than
   presented as analysis.

The parser is addressed through a small protocol (`provenance`, `key`,
`analyse`), so spaCy is a choice and not an assumption: any library that can
produce the same token fields can be dropped in, and the offline fixture parser
in `warp_fixtures.py` implements the same protocol for the tests.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from apps.interstitial.engine import corpus, corpus_text

PARSE_VERSION = "corpus-parse/1"
TOKEN_FORMAT = "corpus-token/1"
SENTENCE_FORMAT = "corpus-parse-sentence/1"
ANALYSIS_FORMAT = "corpus-parse-analysis/1"
CACHE_FORMAT = "corpus-parse-cache/1"
SUMMARY_FORMAT = "corpus-parse-summary/1"
DEFAULT_PARSER = "spacy"
DEFAULT_MODEL = "en_core_web_sm"

# What this layer cannot do, as a fact about it rather than a surprise. Carried
# in every analysis so an exported corpus says it too.
LIMITATIONS = (
    "the model is a general-purpose English pipeline, not a biomedical or "
    "ecological one: binomial nomenclature is routinely mis-parsed (in "
    "en_core_web_sm, \"Quercus rubra\" parses as a proper noun followed by a "
    "finite verb) and taxon and habitat names are often labelled ORG or PERSON",
    "named entities are therefore unreliable on this prose and are recorded as "
    "the parser gave them, for filtering, not as classifications to trust",
    "the article text is converted markdown, so headings, tables and figure "
    "captions are parsed as running text and sentence segmentation across them "
    "is unreliable; a passage view is bounded by the passage's own offsets, "
    "which limits but does not remove this",
    "dependency label sets differ between models (en_core_web_sm emits "
    "ClearNLP labels such as dobj, nsubjpass and neg; a Universal "
    "Dependencies model emits obj, nsubj:pass and advmod); every rule here "
    "accepts both, and the label scheme is recorded in the provenance",
    "terse scientific sentences are the model's weakest case: with a gerund "
    "subject and no determiner, en_core_web_sm routinely attaches the main "
    "verb as a modifier, so \"Grazing increased plant diversity.\" parses with "
    "\"Grazing\" as the root and \"increased\" as an adjectival modifier. A "
    "determiner or a nominal modifier is usually enough to recover the right "
    "analysis, and a larger model (en_core_web_md, _lg or _trf) is the real "
    "fix; the model is a parameter everywhere in this layer for that reason",
    "an out-of-vocabulary ecological term is often tagged as a verb (\"forb\" "
    "in en_core_web_sm), which changes the part-of-speech pattern without "
    "changing the sentence",
    "voice, conditionality and comparison are decided by documented heuristics "
    "over the parse, not by a trained classifier",
    "predicate-argument structures are read off dependency arcs, not from a "
    "semantic role labeller; each argument carries the reliability of the arc "
    "it came from, and obliques are marked low",
    "no coreference resolution: a pronoun is a pronoun here, and resolving it "
    "is the semantic layer's claim, not the parser's",
    "the parser sees one text at a time and has no access to the article's "
    "structure, so a sentence split by a line break in the source is parsed as "
    "it was converted",
)

# --- dependency label sets ----------------------------------------------------------------
# en_core_web_sm emits ClearNLP labels, a UD model emits Universal Dependencies.
# Every rule below accepts both, so swapping the model does not silently empty
# a field.
SUBJECT_DEPS = ("nsubj", "nsubjpass", "nsubj:pass", "csubj", "csubjpass", "csubj:pass",
                "expl")
PASSIVE_SUBJECT_DEPS = ("nsubjpass", "nsubj:pass", "csubjpass", "csubj:pass")
PASSIVE_AUX_DEPS = ("auxpass", "aux:pass")
OBJECT_DEPS = ("dobj", "obj", "iobj", "dative", "obl:arg", "attr", "oprd", "xcomp", "ccomp",
               "acomp")
DIRECT_OBJECT_DEPS = ("dobj", "obj")
AGENT_DEPS = ("agent", "obl:agent")
NEGATION_DEPS = ("neg",)
COORDINATION_DEPS = ("cc", "conj", "preconj", "cc:preconj")
CLAUSE_DEPS = ("conj", "advcl", "ccomp", "xcomp", "acl", "acl:relcl", "relcl", "csubj")
MARK_DEPS = ("mark", "advmod", "prep", "case")

NEGATION_WORDS = ("not", "no", "never", "neither", "nor", "none", "without", "n't", "cannot")
MODAL_LEMMAS = ("can", "could", "may", "might", "must", "shall", "should", "will", "would",
                "ought", "need", "dare")
CONDITIONAL_MARKERS = ("if", "unless", "provided", "providing", "assuming", "whether",
                       "given", "once", "where", "when", "whenever", "should")
COMPARATIVE_TAGS = {"JJR": "comparative", "RBR": "comparative", "JJS": "superlative",
                    "RBS": "superlative"}
COMPARATIVE_WORDS = ("than", "compared", "versus", "vs", "relative", "more", "less", "fewer",
                     "greater", "higher", "lower", "faster", "slower", "longer", "shorter")

# Coarse argument roles read off dependency arcs, with how far each can be
# trusted. `low` means the arc says the token is attached, not what it does.
ARGUMENT_ROLES: dict[str, tuple[str, str]] = {
    "nsubj": ("agent", "high"),
    "nsubjpass": ("patient", "high"), "nsubj:pass": ("patient", "high"),
    "dobj": ("patient", "high"), "obj": ("patient", "high"),
    "iobj": ("recipient", "high"), "dative": ("recipient", "high"),
    "agent": ("agent", "high"), "obl:agent": ("agent", "high"),
    "attr": ("attribute", "medium"), "acomp": ("attribute", "medium"),
    "oprd": ("attribute", "medium"),
    "xcomp": ("clause", "medium"), "ccomp": ("clause", "medium"),
    "advcl": ("clause", "low"),
    "prep": ("oblique", "low"), "obl": ("oblique", "low"), "nmod": ("oblique", "low"),
    "npadvmod": ("oblique", "low"),
}


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


# --- the parser ---------------------------------------------------------------------------

class ParserUnavailable(RuntimeError):
    """The parser or its model is not installed. Carries the command that fixes it."""


_LOADED: dict[tuple[str, tuple[str, ...]], Any] = {}


class SpacyParser:
    """spaCy behind the protocol this module uses: provenance, key, analyse.

    The pipeline is loaded once per process and reused: loading
    `en_core_web_sm` takes seconds, and an analysis takes milliseconds, so a
    second load is the only slow thing that could happen here.
    """

    name = "spacy"

    def __init__(self, model: str = DEFAULT_MODEL, *, disable: Sequence[str] = ()) -> None:
        self.model = model
        self.disable = tuple(disable)
        self._nlp: Any = None

    @property
    def nlp(self) -> Any:
        key = (self.model, self.disable)
        if key not in _LOADED:
            try:
                import spacy
            except ImportError as exc:
                raise ParserUnavailable(
                    "spaCy is not installed. Install it with "
                    "`pip install spacy` and the model with "
                    f"`python -m spacy download {self.model}`.") from exc
            try:
                _LOADED[key] = spacy.load(self.model, disable=list(self.disable))
            except OSError as exc:
                raise ParserUnavailable(
                    f"the spaCy model {self.model!r} is not installed. Install it with "
                    f"`python -m spacy download {self.model}`.") from exc
        self._nlp = _LOADED[key]
        return self._nlp

    def available(self) -> bool:
        try:
            _ = self.nlp  # loading the model is the check
            return True
        except ParserUnavailable:
            return False

    def provenance(self) -> dict[str, Any]:
        """Everything that decides what an analysis says, and nothing else.

        The cache key is derived from this, so a field that does not change the
        parse does not belong in it.
        """
        import importlib.metadata as metadata
        try:
            library = metadata.version("spacy")
        except Exception:
            library = None
        meta = self.nlp.meta
        return {
            "parser": self.name,
            "library_version": library,
            "model": self.model,
            "model_version": meta.get("version"),
            "model_name": f"{meta.get('lang')}_{meta.get('name')}",
            "lang": meta.get("lang"),
            "pipeline": list(self.nlp.pipe_names),
            "disabled": list(self.disable),
            "label_scheme": label_scheme(self.nlp),
            "analysis_version": PARSE_VERSION,
        }

    def analyse(self, text: str, *, offset: int = 0, unit_id: str = "u") -> dict[str, Any]:
        return analysis_of(self.nlp(text), self.provenance(), text,
                           offset=offset, unit_id=unit_id)


def label_scheme(nlp: Any) -> str:
    """Which dependency label set this model emits, for the provenance record."""
    labels = set()
    for name in ("parser", "senter"):
        if name in nlp.pipe_names:
            labels |= set(nlp.get_pipe(name).labels or ())
    if {"nsubj:pass", "obj"} & labels:
        return "universal-dependencies"
    if {"nsubjpass", "dobj"} & labels:
        return "clearnlp"
    return "unknown"


def make_parser(parser: str = DEFAULT_PARSER, model: str = DEFAULT_MODEL, **options: Any) -> Any:
    if parser != "spacy":
        raise ParserUnavailable(f"no adapter for parser {parser!r}; this build supports spaCy "
                                "and anything implementing the same protocol")
    return SpacyParser(model, **options)


def parser_key(provenance: dict[str, Any]) -> str:
    """The cache key's parser half: a short digest of everything that decides a parse."""
    return digest({key: provenance.get(key) for key in
                   ("parser", "library_version", "model", "model_version", "pipeline",
                    "disabled", "analysis_version")})[:16]


# --- tokens and sentences -----------------------------------------------------------------

def token_record(token: Any, *, offset: int, unit_id: str,
                 sentence_index: int) -> dict[str, Any]:
    """One token, with every field the corpus records for it.

    Offsets are shifted by `offset`, so a token of a passage carries the
    character range it occupies in the canonical document text and joins to
    everything else in the corpus by the same arithmetic.
    """
    entity = None
    if getattr(token, "ent_type_", ""):
        entity = {"type": token.ent_type_, "iob": token.ent_iob_,
                  "derived_by": "parser", "validated": False}
    return {
        "format": TOKEN_FORMAT,
        "i": token.i,
        "text": token.text,
        "start": token.idx + offset,
        "end": token.idx + len(token.text) + offset,
        "lemma": token.lemma_,
        "pos": token.pos_,
        "tag": token.tag_,
        "dep": token.dep_,
        "head": token.head.i,
        "head_text": token.head.text,
        "morph": token.morph.to_dict() if hasattr(token, "morph") else {},
        "sentence_id": f"{unit_id}#s{sentence_index}",
        "entity": entity,
        "is_punct": bool(token.is_punct),
        "is_stop": bool(token.is_stop),
        "is_space": bool(token.is_space),
    }


def _in(dep: str, names: Sequence[str]) -> bool:
    return dep in names


def voice_of(sentence: Any) -> dict[str, Any]:
    """Active, passive or neither, with the arcs that decided it.

    A heuristic over the parse, and labelled as one: a passive subject or a
    passive auxiliary is the evidence, and "Seedling density was not affected by
    thinning" is the case it is built for.
    """
    evidence = []
    for token in sentence:
        if _in(token.dep_, PASSIVE_SUBJECT_DEPS):
            evidence.append({"i": token.i, "text": token.text, "dep": token.dep_,
                             "why": "passive subject"})
        elif _in(token.dep_, PASSIVE_AUX_DEPS):
            evidence.append({"i": token.i, "text": token.text, "dep": token.dep_,
                             "why": "passive auxiliary"})
        elif _in(token.dep_, AGENT_DEPS):
            evidence.append({"i": token.i, "text": token.text, "dep": token.dep_,
                             "why": "by-phrase agent"})
    if evidence:
        return {"voice": "passive", "evidence": evidence, "rule": "parser-heuristic/1"}
    subjects = [token for token in sentence if _in(token.dep_, SUBJECT_DEPS)]
    if subjects:
        return {"voice": "active", "rule": "parser-heuristic/1",
                "evidence": [{"i": token.i, "text": token.text, "dep": token.dep_,
                              "why": "subject"} for token in subjects]}
    return {"voice": "none", "evidence": [], "rule": "parser-heuristic/1"}


def subtree(token: Any) -> list[int]:
    return sorted(child.i for child in token.subtree)


def phrase(token: Any, doc: Any) -> str:
    indices = subtree(token)
    return doc[indices[0]:indices[-1] + 1].text


def dependency_tree(root: Any, *, depth: int = 0, limit: int = 40) -> dict[str, Any]:
    """The sentence's tree from its root, as nested arcs.

    The same information as the tokens' head indices, in the shape a reader and
    a rule writer both want. `limit` is a guard against a pathological parse,
    not an expected case.
    """
    node = {"i": root.i, "text": root.text, "lemma": root.lemma_, "pos": root.pos_,
            "dep": root.dep_}
    if depth < limit:
        children = [dependency_tree(child, depth=depth + 1, limit=limit)
                    for child in root.children]
        if children:
            node["children"] = children
    return node


def negation_of(sentence: Any) -> list[dict[str, Any]]:
    """Negation markers, by arc or by morphology, with what they attach to."""
    found = []
    for token in sentence:
        polarity = (token.morph.to_dict().get("Polarity") if hasattr(token, "morph") else None)
        if _in(token.dep_, NEGATION_DEPS) or polarity == "Neg" or \
                (token.lemma_.lower() in NEGATION_WORDS and token.pos_ in ("PART", "ADV", "DET")):
            found.append({"i": token.i, "text": token.text, "lemma": token.lemma_,
                          "dep": token.dep_, "scope_head": token.head.i,
                          "scope_head_text": token.head.text,
                          "scope": subtree(token.head)})
    return found


def modals_of(sentence: Any) -> list[dict[str, Any]]:
    return [{"i": token.i, "text": token.text, "lemma": token.lemma_, "tag": token.tag_,
             "dep": token.dep_, "head": token.head.i, "head_text": token.head.text}
            for token in sentence
            if token.tag_ == "MD" or (token.lemma_.lower() in MODAL_LEMMAS
                                      and token.pos_ in ("AUX", "VERB"))]


def coordination_of(sentence: Any, doc: Any) -> dict[str, Any]:
    """Conjunctions, and the coordinated clauses they join.

    A coordinated clause is a `conj` whose head is a verb: that is the arc that
    makes "Thinning increased density and reduced cover" two claims rather than
    one.
    """
    conjunctions = [{"i": token.i, "text": token.text, "lemma": token.lemma_,
                     "dep": token.dep_, "head": token.head.i}
                    for token in sentence if _in(token.dep_, COORDINATION_DEPS)]
    clauses = []
    for token in sentence:
        if token.dep_ == "conj" and token.head.pos_ in ("VERB", "AUX"):
            clauses.append({"i": token.i, "text": phrase(token, doc), "lemma": token.lemma_,
                            "pos": token.pos_, "head": token.head.i,
                            "head_text": token.head.text, "tokens": subtree(token)})
    return {"conjunctions": conjunctions, "coordinated_clauses": clauses}


def conditionals_of(sentence: Any, doc: Any) -> list[dict[str, Any]]:
    """Conditional constructions: the marker, its clause, and the main clause.

    A heuristic: a conditional marker in a `mark`-like arc over a clause. It
    finds "if", "unless" and "provided that"; it does not find a conditional
    expressed only by mood, and says so rather than guessing.
    """
    found = []
    for token in sentence:
        if token.lemma_.lower() not in CONDITIONAL_MARKERS:
            continue
        if not _in(token.dep_, MARK_DEPS):
            continue
        clause = token.head
        if clause.pos_ not in ("VERB", "AUX", "NOUN", "ADJ"):
            continue
        found.append({"marker": token.text, "marker_lemma": token.lemma_.lower(),
                      "i": token.i, "dep": token.dep_,
                      "clause_head": clause.i, "clause_tokens": subtree(clause),
                      "clause_text": phrase(clause, doc),
                      "main_clause_head": clause.head.i if clause.head.i != clause.i else None,
                      "rule": "parser-heuristic/1"})
    return found


def comparatives_of(sentence: Any, doc: Any) -> list[dict[str, Any]]:
    """Comparative and superlative constructions, by tag then by word."""
    found = []
    for token in sentence:
        kind = COMPARATIVE_TAGS.get(token.tag_)
        if kind is None and token.lemma_.lower() in COMPARATIVE_WORDS:
            kind = "comparison_marker"
        if kind is None:
            continue
        found.append({"i": token.i, "text": token.text, "lemma": token.lemma_,
                      "tag": token.tag_, "pos": token.pos_, "kind": kind,
                      "dep": token.dep_, "head": token.head.i,
                      "compared_with": phrase(token.head, doc) if kind == "comparison_marker"
                      else None})
    return found


def noun_phrases_of(sentence: Any, doc: Any) -> list[dict[str, Any]]:
    """The parser's noun chunks inside this sentence."""
    out = []
    for chunk in getattr(doc, "noun_chunks", []):
        if chunk.start < sentence.start or chunk.end > sentence.end:
            continue
        out.append({"start_token": chunk.start, "end_token": chunk.end, "text": chunk.text,
                    "root_i": chunk.root.i, "root_lemma": chunk.root.lemma_,
                    "root_pos": chunk.root.pos_, "root_dep": chunk.root.dep_})
    return out


def predicate_arguments_of(sentence: Any, doc: Any) -> list[dict[str, Any]]:
    """Predicate-argument structures, where the arcs reliably give them.

    Read off dependency arcs with a fixed table, never from a semantic role
    labeller: each argument carries the arc it came from and how far that arc
    can be trusted (`high` for a subject or object, `low` for an oblique). A
    predicate with no arguments is not reported, because a bare verb is not a
    structure.
    """
    out = []
    for token in sentence:
        if token.pos_ not in ("VERB", "AUX") and token.dep_ != "ROOT":
            continue
        voice = "passive" if any(_in(child.dep_, PASSIVE_AUX_DEPS + PASSIVE_SUBJECT_DEPS)
                                 for child in token.children) else "active"
        arguments = []
        for child in token.children:
            mapped = ARGUMENT_ROLES.get(child.dep_)
            if mapped is None:
                continue
            role, reliability = mapped
            head = child
            if child.dep_ in ("prep", "agent") and list(child.children):
                # A preposition's object is the argument; the preposition names it.
                objects = [grand for grand in child.children if grand.dep_ in ("pobj", "obj")]
                if objects:
                    head = objects[0]
            arguments.append({"role": role, "dep": child.dep_, "reliability": reliability,
                              "marker": child.text if child.dep_ in ("prep", "agent") else None,
                              "head_i": head.i, "head_lemma": head.lemma_, "head_pos": head.pos_,
                              "tokens": subtree(head), "text": phrase(head, doc)})
        if not arguments:
            continue
        out.append({"predicate_i": token.i, "predicate": token.text,
                    "predicate_lemma": token.lemma_, "predicate_pos": token.pos_,
                    "predicate_tag": token.tag_, "voice": voice, "arguments": arguments,
                    "derived_by": "parser", "validated": False,
                    "rule": "dependency-arcs/1"})
    return out


def sentence_record(sentence: Any, doc: Any, *, offset: int, unit_id: str,
                    index: int) -> dict[str, Any]:
    """One sentence's analysis: its tree and everything read off it."""
    root = sentence.root
    voice = voice_of(sentence)
    coordination = coordination_of(sentence, doc)
    return {
        "format": SENTENCE_FORMAT,
        "sentence_id": f"{unit_id}#s{index}",
        "index": index,
        "start": sentence.start_char + offset,
        "end": sentence.end_char + offset,
        "text": sentence.text,
        "tokens": [token.i for token in sentence],
        "dependency_tree": dependency_tree(root),
        "root": {"i": root.i, "text": root.text, "lemma": root.lemma_, "pos": root.pos_,
                 "tag": root.tag_, "dep": root.dep_},
        "voice": voice["voice"],
        "voice_evidence": voice["evidence"],
        "subjects": [{"i": token.i, "text": phrase(token, doc), "head_text": token.text,
                      "lemma": token.lemma_, "pos": token.pos_, "dep": token.dep_,
                      "head": token.head.i, "tokens": subtree(token),
                      "passive": _in(token.dep_, PASSIVE_SUBJECT_DEPS)}
                     for token in sentence if _in(token.dep_, SUBJECT_DEPS)],
        "objects": [{"i": token.i, "text": phrase(token, doc), "head_text": token.text,
                     "lemma": token.lemma_, "pos": token.pos_, "dep": token.dep_,
                     "head": token.head.i, "tokens": subtree(token),
                     "direct": _in(token.dep_, DIRECT_OBJECT_DEPS)}
                    for token in sentence if _in(token.dep_, OBJECT_DEPS)],
        "negation": negation_of(sentence),
        "modals": modals_of(sentence),
        "conjunctions": coordination["conjunctions"],
        "coordinated_clauses": coordination["coordinated_clauses"],
        "conditionals": conditionals_of(sentence, doc),
        "comparatives": comparatives_of(sentence, doc),
        "noun_phrases": noun_phrases_of(sentence, doc),
        "predicate_arguments": predicate_arguments_of(sentence, doc),
        "derived_by": "parser",
        "validated": False,
    }


def analysis_of(doc: Any, provenance: dict[str, Any], text: str, *, offset: int = 0,
                unit_id: str = "u") -> dict[str, Any]:
    """The whole analysis of one text: provenance, tokens, sentences."""
    sentences = list(doc.sents)
    return {
        "format": ANALYSIS_FORMAT,
        "provenance": provenance,
        "parser_key": parser_key(provenance),
        "text_sha256": corpus_text.text_sha256(text),
        "characters": len(text),
        "offset": offset,
        "unit_id": unit_id,
        "tokens": [token_record(token, offset=offset, unit_id=unit_id,
                                sentence_index=index)
                   for index, sentence in enumerate(sentences)
                   for token in sentence],
        "sentences": [sentence_record(sentence, doc, offset=offset, unit_id=unit_id, index=index)
                      for index, sentence in enumerate(sentences)],
        "limitations": list(LIMITATIONS),
        "derived_by": "parser",
        "validated": False,
    }


# --- the cache ----------------------------------------------------------------------------

def cache_dir(directory: Path) -> Path:
    return corpus.corpus_dir(Path(directory)) / "parse"


def cache_path(directory: Path, key: str, kind: str) -> Path:
    return cache_dir(directory) / f"{kind}.{key}.json"


def cache_key(text: str, provenance: dict[str, Any]) -> str:
    """Content plus parser: the same text and the same parser is the same analysis."""
    return f"{corpus_text.text_sha256(text)[:16]}-{parser_key(provenance)}"


def read_cache(directory: Path, key: str, kind: str) -> dict[str, Any] | None:
    path = cache_path(directory, key, kind)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None        # a damaged cache is a cache miss, never an error


def write_cache(directory: Path, key: str, kind: str, analysis: dict[str, Any]) -> Path:
    path = cache_path(directory, key, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(analysis, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)
    return path


def analyse_text(parser: Any, directory: Path, text: str, *, kind: str, offset: int = 0,
                 unit_id: str = "u", refresh: bool = False) -> dict[str, Any]:
    """Analyse a text, or read the analysis back from the cache.

    The cache is keyed by the text's own hash and the parser's provenance, so
    nothing is ever reparsed for no reason and nothing stale is ever read: a new
    parser version is a new key, not an invalidation.
    """
    provenance = parser.provenance()
    key = cache_key(text, provenance)
    if not refresh:
        found = read_cache(Path(directory), key, kind)
        if found is not None and found.get("text_sha256") == corpus_text.text_sha256(text):
            return {**found, "cache": {"key": key, "hit": True}}
    analysis = parser.analyse(text, offset=offset, unit_id=unit_id)
    write_cache(Path(directory), key, kind, analysis)
    return {**analysis, "cache": {"key": key, "hit": False}}


# --- the paper ----------------------------------------------------------------------------

def sentence_unit_id(finding: dict[str, Any]) -> str:
    return f"sentence:{finding['finding_id']}"


def analyse_paper(parser: Any, state: dict[str, Any], directory: Path, *,
                  findings: Iterable[str] | None = None, refresh: bool = False,
                  progress: Callable[[str], None] = lambda _: None) -> dict[str, Any]:
    """Parse the article once and every interstitial sentence, with caching.

    The document is analysed as one text so a passage can be read off it by
    offset, which is also what keeps the parse consistent between two passages
    of the same paragraph. Each sentence is analysed on its own, because that is
    what it is: one sentence, written to stand alone.
    """
    directory = Path(directory)
    structure = corpus.load_structure(directory, state)
    if structure is None:
        return {"format": SUMMARY_FORMAT, "version": PARSE_VERSION,
                "error": "this paper has no converted text, so there is nothing to parse"}
    try:
        provenance = parser.provenance()
    except ParserUnavailable as exc:
        return {"format": SUMMARY_FORMAT, "version": PARSE_VERSION, "error": str(exc),
                "available": False}
    progress("Parsing the article.")
    document = analyse_text(parser, directory, structure["text"], kind="document",
                            unit_id="document", refresh=refresh)
    chosen = set(findings) if findings is not None else None
    sentences, hits = {}, 0
    todo = [finding for finding in state.get("findings") or []
            if (chosen is None or finding["finding_id"] in chosen)
            and (finding.get("sentence") or "").strip()]
    for number, finding in enumerate(todo, 1):
        if number == 1 or number % 20 == 0:
            progress(f"Parsing sentence {number} of {len(todo)}.")
        analysis = analyse_text(parser, directory, finding["sentence"], kind="sentence",
                                unit_id=sentence_unit_id(finding), refresh=refresh)
        hits += bool(analysis["cache"]["hit"])
        sentences[finding["finding_id"]] = analysis["cache"]["key"]
    summary = {
        "format": SUMMARY_FORMAT, "version": PARSE_VERSION, "provenance": provenance,
        "parser_key": parser_key(provenance), "analysed_at": corpus.now(),
        "text_sha256": (((state.get("corpus") or {}).get("document") or {}).get("text")
                        or {}).get("sha256"),
        "document": {"cache_key": document["cache"]["key"],
                     "tokens": len(document["tokens"]),
                     "sentences": len(document["sentences"]),
                     "cache_hit": document["cache"]["hit"]},
        "sentences": {"count": len(sentences), "cache_keys": sentences, "cache_hits": hits},
        "limitations": list(LIMITATIONS),
        "derived_by": "parser", "validated": False, "available": True, "error": None,
    }
    corpus.ensure(state)["parse"] = summary
    return summary


def summary_of(state: dict[str, Any]) -> dict[str, Any] | None:
    return (state.get("corpus") or {}).get("parse")


def load_document_analysis(state: dict[str, Any], directory: Path) -> dict[str, Any] | None:
    summary = summary_of(state)
    if not summary or not summary.get("document"):
        return None
    return read_cache(Path(directory), summary["document"]["cache_key"], "document")


def load_sentence_analysis(state: dict[str, Any], directory: Path,
                           finding_id: str) -> dict[str, Any] | None:
    summary = summary_of(state)
    key = ((summary or {}).get("sentences") or {}).get("cache_keys", {}).get(finding_id)
    if not key:
        return None
    return read_cache(Path(directory), key, "sentence")


# --- reading a span out of an analysis ------------------------------------------------------

def tokens_in(analysis: dict[str, Any], start: int | None,
              end: int | None) -> list[dict[str, Any]]:
    """Every token overlapping a character range, by the offsets it carries."""
    if start is None or end is None:
        return []
    return [token for token in analysis["tokens"]
            if min(end, token["end"]) > max(start, token["start"])]


def heads_of(analysis: dict[str, Any], tokens: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tokens of a set whose head lies outside it: the subtree roots it spans.

    One head for a phrase, several for a span that cuts across the tree, which
    is itself worth knowing about an alignment.
    """
    inside = {token["i"] for token in tokens}
    return [token for token in tokens
            if token["head"] not in inside or token["head"] == token["i"]]


def subtree_of(analysis: dict[str, Any], index: int) -> list[int]:
    """The token indices under one token, from the stored head links."""
    children: dict[int, list[int]] = {}
    for token in analysis["tokens"]:
        if token["head"] != token["i"]:
            children.setdefault(token["head"], []).append(token["i"])
    out, stack = [], [index]
    while stack:
        current = stack.pop()
        out.append(current)
        stack += children.get(current, [])
    return sorted(out)


def sentence_for(analysis: dict[str, Any], token: dict[str, Any]) -> dict[str, Any] | None:
    return next((sentence for sentence in analysis["sentences"]
                 if sentence["sentence_id"] == token["sentence_id"]), None)


def passage_view(analysis: dict[str, Any], passage: dict[str, Any]) -> dict[str, Any]:
    """One source passage's share of the document analysis.

    The sentences the passage touches and the tokens inside it, with the
    document's own offsets kept, so a passage view and a sentence analysis can
    be compared token for token.
    """
    tokens = tokens_in(analysis, passage.get("start"), passage.get("end"))
    ids = {token["sentence_id"] for token in tokens}
    sentences = [sentence for sentence in analysis["sentences"]
                 if sentence["sentence_id"] in ids]
    return {
        "format": ANALYSIS_FORMAT, "unit": "source_passage",
        "passage_id": passage.get("passage_id"), "text_id": passage.get("text_id"),
        "start": passage.get("start"), "end": passage.get("end"),
        "provenance": analysis["provenance"], "parser_key": analysis["parser_key"],
        "tokens": tokens, "sentences": sentences,
        "sentence_ids": sorted(ids),
        "derived_by": "parser", "validated": False,
    }


# --- the semantic layer, mapped onto the syntax ---------------------------------------------

def span_syntax(analysis: dict[str, Any] | None, start: int | None,
                end: int | None) -> dict[str, Any]:
    """Which tokens and which dependency subtrees a character span covers."""
    if analysis is None:
        return {"tokens": [], "heads": [], "subtrees": [], "available": False}
    tokens = tokens_in(analysis, start, end)
    heads = heads_of(analysis, tokens)
    return {
        "available": True,
        "tokens": [{key: token[key] for key in
                    ("i", "text", "lemma", "pos", "tag", "dep", "head", "start", "end")}
                   for token in tokens],
        "heads": [{"i": token["i"], "text": token["text"], "lemma": token["lemma"],
                   "pos": token["pos"], "tag": token["tag"], "dep": token["dep"],
                   "head": token["head"]} for token in heads],
        "subtrees": [{"head": token["i"], "tokens": subtree_of(analysis, token["i"])}
                     for token in heads],
        "sentence_ids": sorted({token["sentence_id"] for token in tokens}),
    }


def role_syntax(state: dict[str, Any], directory: Path, finding: dict[str, Any]) -> dict[str, Any]:
    """Every semantic role of a sentence, mapped onto tokens and subtrees.

    The join between the two layers, and deliberately a join rather than a
    merge: the roles and operations are `corpus_align.py`'s proposals, the
    tokens and arcs are the parser's, and each record says which is which.
    """
    found = finding.get("alignments")
    document = load_document_analysis(state, directory)
    sentence = load_sentence_analysis(state, directory, finding["finding_id"])
    out = {"finding_id": finding["finding_id"], "roles": [],
           "parse_available": bool(document or sentence),
           "alignments_available": isinstance(found, dict)}
    if not isinstance(found, dict):
        return out
    for record in found.get("alignments") or []:
        source = [span_syntax(document, span.get("start"), span.get("end"))
                  for span in record.get("source_spans") or []]
        target = [span_syntax(sentence, span.get("start"), span.get("end"))
                  for span in record.get("sentence_spans") or []]
        out["roles"].append({
            "alignment_id": record.get("alignment_id"),
            "role": record.get("role"),
            "operations": record.get("operations"),
            "evidence_class": record.get("evidence_class"),
            "alignment_status": record.get("status"),
            "proposed_by": record.get("proposed_by", "llm"),
            "source_syntax": source,
            "sentence_syntax": target,
            "sentence_heads": [head for span in target for head in span["heads"]],
            "source_heads": [head for span in source for head in span["heads"]],
            "derived_by": "parser+alignment",
            "validated": bool((found.get("review") or {}).get("decision") == "accepted"),
        })
    return out


# --- export ---------------------------------------------------------------------------------

def parse_records(state: dict[str, Any], directory: Path, *,
                  max_passages: int | None = None) -> list[dict[str, Any]]:
    """The analyses the corpus exports: each interstitial sentence, each cited passage.

    The whole document analysis is not exported - fifteen thousand tokens of
    converted markdown is not a dataset anyone wants - but every passage an
    alignment or an extraction actually cites is, with the document's own
    offsets.
    """
    directory = Path(directory)
    summary = summary_of(state)
    if not summary or summary.get("error"):
        return []
    document = load_document_analysis(state, directory)
    doc_id = corpus.doc_id_of(state)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for finding in state.get("findings") or []:
        analysis = load_sentence_analysis(state, directory, finding["finding_id"])
        if analysis is None:
            continue
        identifier = corpus.sentence_id(doc_id, finding.get("run_id") or "",
                                        finding["finding_id"])
        out.append({**{key: analysis[key] for key in
                       ("format", "provenance", "parser_key", "text_sha256", "characters",
                        "tokens", "sentences", "derived_by", "validated")},
                    "unit": "interstitial_sentence", "doc_id": doc_id,
                    "paper_id": state.get("id"), "sentence_id": identifier,
                    "finding_id": finding["finding_id"],
                    "sentence_revision": finding.get("revision", 0)})
    if document is None:
        return out
    passages = (state.get("corpus") or {}).get("passages") or {}
    cited = []
    for finding in state.get("findings") or []:
        cited += list(finding.get("passage_ids") or [])
        cited += corpus.alignment_passages(finding)
    for identifier in cited:
        if identifier in seen or identifier not in passages:
            continue
        seen.add(identifier)
        if max_passages is not None and len(seen) > max_passages:
            break
        view = passage_view(document, passages[identifier])
        out.append({**view, "doc_id": doc_id, "paper_id": state.get("id")})
    return out
