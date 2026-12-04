"""A controlled natural language between the prose and the knowledge graph.

The tool keeps three representations of one finding, and this module adds the
third without touching the first two:

1. **the original scientific prose** - the article's own characters, as a
   source passage of the corpus (`corpus.py`);
2. **the human-readable interstitial sentence** - what a reviewer verifies and
   what everything downstream is annotated from (`finding["sentence"]`);
3. **the controlled sentence** - the same claim in a closed grammar, which a
   parser can turn into a typed record without a model
   (`finding["cnl"]`, this module).

The third is not a replacement for the second. A reviewer reads and edits the
sentence; the controlled form exists so that the step from language to
structure stops being a model call. An LLM may write the controlled sentence to
begin with - that is what `corpus_cnl_prompts.md` is for - but **everything
after that is deterministic**: parse, validate, serialize and convert all run
with no generative AI anywhere.

The shape is one relationship per statement:

    [SOURCE] MODALITY? NOT? PREDICATE [TARGET] CONTEXT* .

What the language is careful about:

- **Predicates are not collapsed.** `INCREASES`, `DECREASES` and `INFLUENCES`
  are three predicates, not one with a sign; an association with a sign is not
  an influence; `NO_DETECTED_EFFECT_ON` (a measured null) is not `NOT CAUSES`
  (a denied claim); necessity and sufficiency are their own predicates. The
  registry below says what each one commits to, and two predicates are never
  merged because their English happens to look alike.
- **Nothing is quietly dropped.** Uncertainty is a modality, negation is its own
  token, and conditionality, attribution, comparison group, measurement and
  every contextual qualifier have a keyword of their own. Anything the writer
  could not fit goes in `NOTE`, where it is visibly uninterpreted rather than
  silently lost.
- **It abstains.** A sentence that does not conform is reported invalid with
  the position and what was expected; a genuinely ambiguous one is reported
  ambiguous with its readings. Neither is repaired by guessing.
- **It reuses groundings and never invents them.** A filler may carry an
  ontology identifier (`[mean dune height | PATO:0000119]`), which is recorded
  as a reused grounding. Without one the grounding status is `unresolved`, and
  `ground()` will fill it in only from terms an annotation actually selected -
  marking them `validated` only where a person accepted that annotation.

The language is deliberately **independent of any knowledge graph schema**.
Nothing here mentions WARP; converting a record into it is
`research/corpus_cnl_adapters.py`'s job, behind an adapter interface, so the controlled
language can outlive a schema version.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Sequence

CNL_FORMAT = "corpus-cnl/1"
RECORD_FORMAT = "corpus-cnl-record/1"
GRAMMAR_VERSION = "cnl-grammar/1"
REGISTRY_VERSION = "cnl-predicates/1"
PARSE_VERSION = "cnl-parse/1"
GRAMMAR_PATH = Path(__file__).resolve().parent / "corpus_cnl_grammar.lark"

STATUSES = ("parsed", "invalid", "ambiguous", "empty")
GROUNDING_STATUSES = ("validated", "proposed", "unresolved", "conflict")


# --- the predicate registry -----------------------------------------------------------------

@dataclass(frozen=True)
class Predicate:
    """One predicate of the controlled language, and what asserting it commits to.

    `family` is the kind of claim, `direction` its sign, and `causal` whether it
    claims causation at all. Those three fields are what an adapter reads, and
    what keeps two predicates from being merged because their English looks
    alike: `INCREASES` and `POSITIVELY_ASSOCIATED_WITH` share a direction and
    differ on `causal`, which is the whole distinction.
    """

    name: str
    family: str
    direction: str
    causal: bool
    description: str
    since: str = REGISTRY_VERSION
    symmetric: bool = False
    null_result: bool = False
    modal_feature: str | None = None       # necessity / sufficiency, where that is the claim


FAMILIES = ("influence", "association", "causation", "enablement", "prevention",
            "necessity", "sufficiency", "null")
DIRECTIONS = ("positive", "negative", "unspecified", "none")

REGISTRY: dict[str, Predicate] = {entry.name: entry for entry in (
    Predicate("INCREASES", "influence", "positive", True,
              "The source raises the target. A directed influence: the text says which way it "
              "went, and says the source brought it about."),
    Predicate("DECREASES", "influence", "negative", True,
              "The source lowers the target. The negative counterpart of INCREASES, and not the "
              "negation of it: a measured decrease is an effect, not an absent effect."),
    Predicate("INFLUENCES", "influence", "unspecified", True,
              "The source changes the target, with no direction stated. Use it where the text "
              "reports an effect but not its sign; do not guess a sign to make it INCREASES."),
    Predicate("POSITIVELY_ASSOCIATED_WITH", "association", "positive", False,
              "The two vary together, with no causal commitment. Distinct from INCREASES: the "
              "sign is the same and the causal claim is not.", symmetric=True),
    Predicate("NEGATIVELY_ASSOCIATED_WITH", "association", "negative", False,
              "The two vary inversely, with no causal commitment.", symmetric=True),
    Predicate("ASSOCIATED_WITH", "association", "unspecified", False,
              "The two are associated, with neither a sign nor a causal commitment.",
              symmetric=True),
    Predicate("CAUSES", "causation", "unspecified", True,
              "The source produces the target. Causation as such, without a direction of "
              "change: use INCREASES or DECREASES where the text gives one."),
    Predicate("ENABLES", "enablement", "positive", True,
              "The source makes the target possible or easier without being sufficient for it. "
              "Weaker than CAUSES and not the same as INCREASES."),
    Predicate("PREVENTS", "prevention", "negative", True,
              "The source stops the target from occurring. Not DECREASES, which lowers a "
              "quantity, and not NOT CAUSES, which denies a relationship."),
    Predicate("REQUIRES", "necessity", "none", True,
              "The target does not occur without the source: the source is necessary. A claim "
              "about necessity, not about magnitude.", modal_feature="necessity"),
    Predicate("SUFFICIENT_FOR", "sufficiency", "none", True,
              "The source on its own brings the target about: the source is sufficient. Not "
              "the same as CAUSES, which leaves sufficiency open.", modal_feature="sufficiency"),
    Predicate("NO_DETECTED_EFFECT_ON", "null", "none", False,
              "The relationship was looked for and not found: a measured null result. Kept "
              "apart from NOT CAUSES, which denies a claim without reporting a measurement, "
              "because a null finding is evidence and a denial is not.", null_result=True),
)}

# Modality: what the text commits to epistemically. `hedged` is what a
# downstream schema usually wants; the token itself is kept so the distinction
# between "we observed" and "we infer" is not thrown away.
MODALITIES: dict[str, dict[str, Any]] = {
    "OBSERVED": {"epistemic": "observed", "hedged": False,
                 "use": "the authors report observing it"},
    "MEASURED": {"epistemic": "measured", "hedged": False,
                 "use": "the authors report a measurement of it"},
    "REPORTED": {"epistemic": "reported", "hedged": False,
                 "use": "stated by the source without a measurement given here"},
    "INFERRED": {"epistemic": "inferred", "hedged": True,
                 "use": "the authors reason to it rather than observing it"},
    "PREDICTED": {"epistemic": "predicted", "hedged": True,
                  "use": "stated as an expectation, not an outcome"},
    "MAY": {"epistemic": "possible", "hedged": True, "use": "the authors' own hedge"},
    "LIKELY": {"epistemic": "likely", "hedged": True, "use": "the authors' own hedge"},
    "UNLIKELY": {"epistemic": "unlikely", "hedged": True, "use": "the authors' own hedge"},
    "UNCERTAIN": {"epistemic": "uncertain", "hedged": True,
                  "use": "the text states the relationship is uncertain"},
}

# Context keys. Each takes one bracketed filler and may repeat: two sites are
# two WHERE clauses, not one guess about which was meant.
CONTEXT_KEYS: dict[str, dict[str, Any]] = {
    "WHERE": {"kind": "spatial", "use": "the place, site, region or habitat"},
    "WHEN": {"kind": "temporal", "use": "the date, season, duration or lag"},
    "POPULATION": {"kind": "population", "use": "the taxa, cohort or life stage"},
    "UNDER": {"kind": "experimental", "use": "the treatment, design or ambient conditions"},
    "IF": {"kind": "conditional", "use": "the condition the claim holds under"},
    "VERSUS": {"kind": "comparison", "use": "what the effect was assessed against"},
    "AMOUNT": {"kind": "measurement",
               "use": "the value, unit, interval or statistic, verbatim"},
    "ATTRIBUTION": {"kind": "attribution",
                    "use": "whose finding it is: a controlled value",
                    "values": ("AUTHORS_DATA", "AUTHORS_CLAIM", "CITED")},
    "NOTE": {"kind": "note",
             "use": "anything the grammar cannot hold, kept visibly uninterpreted"},
}
ATTRIBUTIONS = CONTEXT_KEYS["ATTRIBUTION"]["values"]

# The order a record is written back out in, so serializing is canonical and a
# round trip is a fixed point.
CONTEXT_ORDER = ("IF", "WHERE", "WHEN", "POPULATION", "UNDER", "VERSUS", "AMOUNT",
                 "ATTRIBUTION", "NOTE")
assert set(CONTEXT_ORDER) == set(CONTEXT_KEYS)


def registry(version: str = REGISTRY_VERSION) -> dict[str, Any]:
    """The predicate registry as data, for documentation and for an export."""
    return {
        "version": version,
        "families": list(FAMILIES),
        "directions": list(DIRECTIONS),
        "predicates": {name: asdict(entry) for name, entry in REGISTRY.items()},
        "modalities": {name: dict(entry) for name, entry in MODALITIES.items()},
        # Tuples would survive a dict copy but not a JSON round trip, and this
        # is an exported artefact: everything here is JSON-native.
        "context_keys": {key: {name: (list(value) if isinstance(value, tuple) else value)
                               for name, value in entry.items()}
                         for key, entry in CONTEXT_KEYS.items()},
        "grammar": GRAMMAR_VERSION,
    }


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


# --- the typed record ------------------------------------------------------------------------

@dataclass(frozen=True)
class Grounding:
    """What is known about a filler's ontology identity, including nothing."""

    status: str = "unresolved"
    identifier: str | None = None
    label: str | None = None
    source: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Filler:
    """One role filler: its own words, and its grounding if it has one."""

    text: str
    grounding: Grounding = field(default_factory=Grounding)

    def as_dict(self) -> dict[str, Any]:
        return {"text": self.text, "grounding": self.grounding.as_dict()}


@dataclass(frozen=True)
class Context:
    key: str
    filler: Filler

    @property
    def kind(self) -> str:
        return CONTEXT_KEYS[self.key]["kind"]

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "kind": self.kind, **self.filler.as_dict()}


@dataclass(frozen=True)
class Statement:
    """The intermediate semantic record: one relationship, fully typed.

    This is what a downstream adapter reads and what the serializer writes
    back. It carries no schema's vocabulary and no model's opinion: every field
    came from the controlled sentence by a deterministic parse.
    """

    source: Filler
    predicate: str
    target: Filler
    modality: str | None = None
    negated: bool = False
    contexts: tuple[Context, ...] = ()

    @property
    def entry(self) -> Predicate:
        return REGISTRY[self.predicate]

    def context(self, key: str) -> list[Filler]:
        return [item.filler for item in self.contexts if item.key == key]

    def first(self, key: str) -> Filler | None:
        found = self.context(key)
        return found[0] if found else None

    @property
    def attribution(self) -> str | None:
        found = self.first("ATTRIBUTION")
        return found.text if found else None

    @property
    def hedged(self) -> bool:
        return bool(MODALITIES.get(self.modality or "", {}).get("hedged"))

    def as_dict(self) -> dict[str, Any]:
        entry = self.entry
        return {
            "format": RECORD_FORMAT,
            "registry_version": REGISTRY_VERSION,
            "grammar_version": GRAMMAR_VERSION,
            "source": self.source.as_dict(),
            "predicate": {"name": self.predicate, "family": entry.family,
                          "direction": entry.direction, "causal": entry.causal,
                          "null_result": entry.null_result, "symmetric": entry.symmetric,
                          "modal_feature": entry.modal_feature},
            "target": self.target.as_dict(),
            "modality": ({"token": self.modality, **MODALITIES[self.modality]}
                         if self.modality else None),
            "negated": self.negated,
            "hedged": self.hedged,
            "contexts": [item.as_dict() for item in self.contexts],
            "record_id": self.record_id,
        }

    @property
    def record_id(self) -> str:
        """Derived from the record, so the same claim gets the same identifier."""
        # Sorted, so two spellings of one claim share an identifier: the order
        # the contexts were written in is surface, not content.
        return "cnl:" + digest([_fold(self.source.text), self.predicate,
                                _fold(self.target.text), self.modality, self.negated,
                                sorted((item.key, _fold(item.filler.text),
                                        item.filler.grounding.identifier)
                                       for item in self.contexts)])[:16]


# --- the grammar -----------------------------------------------------------------------------

def _alternation(names: Iterable[str]) -> str:
    """A regex alternation of keywords, longest first so no keyword shadows another."""
    return "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))


def grammar_text(path: Path | str = GRAMMAR_PATH) -> str:
    """The grammar file with its keyword terminals filled from the registry.

    The keywords live in one place - the registry above - and are interpolated
    into the grammar, so a predicate cannot exist in the language without
    existing in the registry, or the other way round.
    """
    template = Path(path).read_text(encoding="utf-8")
    for name, keywords in (("modalities", MODALITIES), ("predicates", REGISTRY),
                           ("context_keys", CONTEXT_KEYS)):
        template = template.replace("{{" + name + "}}", _alternation(keywords))
    return template


class GrammarUnavailable(RuntimeError):
    """Lark is not installed. Carries the command that fixes it."""


_PARSERS: dict[tuple[str, str], Any] = {}


def _lark(grammar: str, ambiguity: str = "explicit") -> Any:
    key = (digest(grammar), ambiguity)
    if key not in _PARSERS:
        try:
            import lark
        except ImportError as exc:
            raise GrammarUnavailable(
                "Lark is not installed, so controlled sentences cannot be parsed. "
                "Install it with `pip install lark`.") from exc
        # Earley with explicit ambiguity: the shipped grammar is unambiguous, so
        # this costs nothing and means an ambiguous *extension* is reported as
        # ambiguous instead of being resolved behind the extender's back.
        _PARSERS[key] = lark.Lark(grammar, start="start", parser="earley",
                                  ambiguity=ambiguity, propagate_positions=True)
    return _PARSERS[key]


def available() -> bool:
    try:
        _lark(grammar_text())
        return True
    except GrammarUnavailable:
        return False


# --- parsing ----------------------------------------------------------------------------------

def _filler_of(tree: Any) -> Filler:
    text, curie = "", None
    for token in tree.children:
        if getattr(token, "type", None) == "FILLER_TEXT":
            text = str(token).strip()
        elif getattr(token, "type", None) == "CURIE":
            curie = str(token).strip()
    grounding = (Grounding(status="validated", identifier=curie, source="controlled-sentence")
                 if curie else Grounding())
    return Filler(text=re.sub(r"\s+", " ", text), grounding=grounding)


def _ast(tree: Any, depth: int = 0) -> Any:
    """The parse tree as plain data: the typed record's provenance, not its content."""
    if not hasattr(tree, "data"):
        return {"token": getattr(tree, "type", None), "value": str(tree)}
    return {"rule": str(tree.data),
            "children": [_ast(child, depth + 1) for child in tree.children]}


def _ambiguous(tree: Any) -> bool:
    if hasattr(tree, "data") and str(tree.data) == "_ambig":
        return True
    return any(_ambiguous(child) for child in getattr(tree, "children", [])
               if hasattr(child, "children") or hasattr(child, "data"))


def _readings(tree: Any) -> list[str]:
    """The distinct rule paths an ambiguous tree offers, for the report."""
    if hasattr(tree, "data") and str(tree.data) == "_ambig":
        return [json.dumps(_ast(child), sort_keys=True) for child in tree.children]
    for child in getattr(tree, "children", []):
        if hasattr(child, "children"):
            found = _readings(child)
            if found:
                return found
    return []


def parse(text: str, *, grammar: str | None = None) -> dict[str, Any]:
    """Parse one controlled sentence. Never guesses, never raises on bad input.

    Returns `status`: `parsed` with a typed `statement`, `invalid` with the
    position and what was expected, `ambiguous` with the readings, or `empty`.
    An invalid sentence is an answer, not an exception: the point of the layer
    is to be able to say "this does not conform" about an LLM's output.
    """
    result: dict[str, Any] = {"format": CNL_FORMAT, "parse_version": PARSE_VERSION,
                              "grammar_version": GRAMMAR_VERSION,
                              "registry_version": REGISTRY_VERSION,
                              "text": text, "status": "invalid", "statement": None,
                              "record": None, "errors": [], "ast": None,
                              "derived_by": "grammar", "validated": False}
    if not (text or "").strip():
        return {**result, "status": "empty",
                "errors": [{"kind": "empty", "message": "no controlled sentence was given"}]}
    try:
        parser = _lark(grammar or grammar_text())
    except GrammarUnavailable as exc:
        return {**result, "errors": [{"kind": "unavailable", "message": str(exc)}]}
    import lark
    try:
        tree = parser.parse(text)
    except lark.exceptions.UnexpectedInput as exc:
        expected = sorted(str(item) for item in getattr(exc, "expected", None) or
                          getattr(exc, "allowed", None) or [])
        return {**result, "errors": [{
            "kind": "unexpected_input",
            "message": str(exc).splitlines()[0],
            "line": getattr(exc, "line", None), "column": getattr(exc, "column", None),
            "expected": expected,
            "predicates": sorted(REGISTRY), "modalities": sorted(MODALITIES),
            "context_keys": sorted(CONTEXT_KEYS)}]}
    except lark.exceptions.LarkError as exc:
        return {**result, "errors": [{"kind": "grammar_error", "message": str(exc)}]}
    if _ambiguous(tree):
        # Two readings and no rule to choose between them: abstain and say so.
        return {**result, "status": "ambiguous", "ast": _ast(tree),
                "errors": [{"kind": "ambiguous",
                            "message": "this sentence has more than one reading under the "
                                       "grammar; it was not resolved",
                            "readings": _readings(tree)}]}
    statement, problems = _statement_of(tree)
    if problems or statement is None:
        return {**result, "ast": _ast(tree), "errors": problems}
    return {**result, "status": "parsed", "statement": statement,
            "record": statement.as_dict(), "ast": _ast(tree), "errors": []}


def _statement_of(tree: Any) -> tuple[Statement | None, list[dict[str, Any]]]:
    """Build the typed record from a parse tree, checking what the grammar cannot."""
    problems: list[dict[str, Any]] = []
    source = target = None
    predicate = modality = None
    negated = False
    contexts: list[Context] = []
    statement = next((node for node in tree.iter_subtrees()
                      if str(node.data) == "statement"), None)
    if statement is None:
        return None, [{"kind": "grammar_error", "message": "no statement in the parse tree"}]
    for child in statement.children:
        name = str(getattr(child, "data", getattr(child, "type", "")))
        if name == "source":
            source = _filler_of(child.children[0])
        elif name == "target":
            target = _filler_of(child.children[0])
        elif name == "predicate":
            predicate = str(child.children[0])
        elif name == "modality":
            modality = str(child.children[0])
        elif name == "negation":
            negated = True
        elif name == "context":
            key = str(child.children[0])
            contexts.append(Context(key=key, filler=_filler_of(child.children[1])))
    for role, filler in (("source", source), ("target", target)):
        if filler is None or not filler.text:
            problems.append({"kind": "empty_filler", "role": role,
                             "message": f"the {role} filler is empty; a role with nothing in "
                                        "it is not a claim"})
    if predicate not in REGISTRY:
        problems.append({"kind": "unknown_predicate", "value": predicate,
                         "message": f"{predicate!r} is not in {REGISTRY_VERSION}",
                         "predicates": sorted(REGISTRY)})
    for item in contexts:
        if not item.filler.text:
            problems.append({"kind": "empty_filler", "role": item.key,
                             "message": f"the {item.key} filler is empty"})
        values = CONTEXT_KEYS[item.key].get("values")
        if values and item.filler.text.split(":")[0].strip().upper() not in values:
            problems.append({"kind": "uncontrolled_value", "role": item.key,
                             "value": item.filler.text, "allowed": list(values),
                             "message": f"{item.key} takes a controlled value, one of "
                                        + ", ".join(values)})
    if problems or source is None or target is None or predicate is None:
        return None, problems
    return Statement(source=source, predicate=predicate, target=target, modality=modality,
                     negated=negated, contexts=tuple(contexts)), []


# --- serializing -------------------------------------------------------------------------------

def serialize(statement: Statement) -> str:
    """Write a record back out as a controlled sentence, canonically.

    Canonical means one spelling per record: the contexts in `CONTEXT_ORDER`,
    one space between tokens, groundings written back out. So
    `parse(serialize(parse(text)))` is a fixed point, which is what the
    round-trip tests check.
    """
    pieces = [_filler_text(statement.source)]
    if statement.modality:
        pieces.append(statement.modality)
    if statement.negated:
        pieces.append("NOT")
    pieces.append(statement.predicate)
    pieces.append(_filler_text(statement.target))
    for key in CONTEXT_ORDER:
        for item in statement.contexts:
            if item.key == key:
                pieces.append(f"{key} {_filler_text(item.filler)}")
    return " ".join(pieces) + " ."


def _filler_text(filler: Filler) -> str:
    identifier = filler.grounding.identifier
    inside = filler.text if not identifier else f"{filler.text} | {identifier}"
    return f"[{inside}]"


def canonical(text: str) -> dict[str, Any]:
    """Parse and re-serialize, for the one-call "is this canonical?" question."""
    parsed = parse(text)
    if parsed["status"] != "parsed":
        return parsed
    written = serialize(parsed["statement"])
    return {**parsed, "canonical": written, "was_canonical": written == text.strip()}


def equivalent(first: Statement, second: Statement) -> bool:
    """Whether two records make the same claim.

    Filler wording is compared case- and whitespace-insensitively, because that
    is surface; the predicate, modality, negation, groundings and every context
    must match exactly, because those are the claim.
    """
    def key(statement: Statement) -> Any:
        return (_fold(statement.source.text), statement.source.grounding.identifier,
                statement.predicate, _fold(statement.target.text),
                statement.target.grounding.identifier, statement.modality, statement.negated,
                sorted((item.key, _fold(item.filler.text), item.filler.grounding.identifier)
                       for item in statement.contexts))
    return key(first) == key(second)


def _fold(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


# --- grounding ---------------------------------------------------------------------------------

def ground(statement: Statement, terms: Sequence[dict[str, Any]], *,
           validated: bool = False) -> tuple[Statement, dict[str, Any]]:
    """Reuse ontology identifiers a downstream annotation already selected.

    A filler that already carries an identifier keeps it. One that does not is
    matched against the terms by label, and gets an identifier only on a single
    unambiguous match: several matches are a `conflict` and none is
    `unresolved`. Nothing is invented, and `validated` is true only when the
    caller says a person accepted the annotation those terms came from.
    """
    by_label: dict[str, list[dict[str, Any]]] = {}
    for term in terms or []:
        if term.get("id") and term.get("label"):
            by_label.setdefault(_fold(term["label"]), []).append(term)
    report: dict[str, Any] = {"version": CNL_FORMAT, "matched": {}, "unresolved": [], "conflicts": [],
              "reused": [], "validated": bool(validated)}

    def resolve(role: str, filler: Filler) -> Filler:
        if filler.grounding.identifier:
            report["reused"].append({"role": role, "id": filler.grounding.identifier})
            return filler
        found = by_label.get(_fold(filler.text)) or []
        if len(found) == 1:
            term = found[0]
            report["matched"][role] = {"id": term["id"], "label": term["label"]}
            return replace(filler, grounding=Grounding(
                status="validated" if validated else "proposed",
                identifier=term["id"], label=term["label"],
                source="annotation" if validated else "annotation (not accepted)"))
        if len(found) > 1:
            report["conflicts"].append({"role": role, "text": filler.text,
                                        "ids": [term["id"] for term in found]})
            return replace(filler, grounding=Grounding(status="conflict", label=filler.text,
                                                       source="annotation"))
        report["unresolved"].append({"role": role, "text": filler.text})
        return replace(filler, grounding=Grounding(status="unresolved"))

    contexts = tuple(Context(key=item.key, filler=resolve(item.key, item.filler))
                     if item.key in ("POPULATION", "WHERE") else item
                     for item in statement.contexts)
    return replace(statement, source=resolve("source", statement.source),
                   target=resolve("target", statement.target), contexts=contexts), report


# --- the finding's third representation ----------------------------------------------------------

def envelope(text: str, *, generated_by: str = "llm", model: dict[str, Any] | None = None,
             prompt: dict[str, Any] | None = None, sentence: str | None = None,
             previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """A finding's controlled representation, beside its sentence and never over it.

    The envelope holds the controlled text, who wrote it, the deterministic
    parse of it, and the sentence it is a representation of - so a sentence
    edited afterwards makes the controlled form stale instead of quietly
    describing a wording nobody has.
    """
    from apps.interstitial.engine import corpus_text
    parsed = parse(text or "")
    return {
        "format": CNL_FORMAT,
        "grammar_version": GRAMMAR_VERSION,
        "registry_version": REGISTRY_VERSION,
        "created": _now(),
        "text": text,
        "generated_by": generated_by,
        "model": model,
        "prompt": prompt,
        "sentence_sha256": corpus_text.text_sha256(sentence or ""),
        "status": parsed["status"],
        "record": parsed["record"],
        "errors": parsed["errors"],
        "canonical": (serialize(parsed["statement"]) if parsed["status"] == "parsed" else None),
        "drafts": list((previous or {}).get("drafts") or []) + (
            [{"created": _now(), "text": text, "generated_by": generated_by}] if text else []),
        "review": None,
    }


def _now() -> str:
    from apps.interstitial.engine import review_state
    return review_state.now()


def staleness(finding: dict[str, Any]) -> dict[str, Any]:
    """Whether a finding's controlled sentence still represents its sentence."""
    from apps.interstitial.engine import corpus_text
    found = finding.get("cnl")
    if not isinstance(found, dict):
        return {"status": "none", "reasons": ["no controlled sentence"]}
    if found.get("sentence_sha256") != corpus_text.text_sha256(finding.get("sentence") or ""):
        return {"status": "stale",
                "reasons": ["the interstitial sentence was edited after this controlled "
                            "sentence was written"]}
    if found.get("status") != "parsed":
        return {"status": found.get("status") or "invalid",
                "reasons": [error.get("message") for error in found.get("errors") or []]}
    review = found.get("review") or {}
    if review.get("decision") == "accepted":
        return {"status": "accepted", "reasons": []}
    if review.get("decision") == "rejected":
        return {"status": "rejected", "reasons": ["a reviewer rejected it"]}
    return {"status": "parsed", "reasons": []}


def needs_cnl(finding: dict[str, Any]) -> bool:
    if finding.get("review") == "ignored":
        return False
    return staleness(finding)["status"] in ("none", "stale", "invalid", "ambiguous", "empty")


def review(finding: dict[str, Any], *, by: str, decision: str) -> dict[str, Any]:
    if decision not in ("accepted", "rejected", "pending"):
        raise ValueError("decision must be accepted, rejected or pending")
    found = finding["cnl"]
    if decision == "pending":
        found["review"] = None
    else:
        found["review"] = {"decision": decision, "by": by, "at": _now(),
                           "sentence_sha256": found.get("sentence_sha256")}
    return found


def statement_of(finding: dict[str, Any]) -> Statement | None:
    """The typed record of a finding's controlled sentence, reparsed from its text.

    Reparsed rather than rehydrated: the record in the envelope is data for a
    reader, and the grammar is the only thing that turns text into a statement.
    """
    found = finding.get("cnl")
    if not isinstance(found, dict) or not found.get("text"):
        return None
    parsed = parse(found["text"])
    return parsed["statement"] if parsed["status"] == "parsed" else None


def records_for(state: dict[str, Any], finding: dict[str, Any], *,
                sentence_id: str) -> list[dict[str, Any]]:
    """The export's view of one finding's controlled representation."""
    found = finding.get("cnl")
    if not isinstance(found, dict):
        return []
    return [{
        "format": CNL_FORMAT, "doc_id": _doc_id(state), "paper_id": state.get("id"),
        "sentence_id": sentence_id, "finding_id": finding.get("finding_id"),
        "sentence": finding.get("sentence"),
        "sentence_revision": finding.get("revision", 0),
        "controlled_sentence": found.get("text"),
        "canonical_sentence": found.get("canonical"),
        "grammar_version": found.get("grammar_version"),
        "registry_version": found.get("registry_version"),
        "generated_by": found.get("generated_by"),
        "model": (found.get("model") or {}).get("model"),
        "prompt_id": (found.get("prompt") or {}).get("id"),
        "parse_status": found.get("status"),
        "cnl_status": staleness(finding)["status"],
        "errors": found.get("errors") or [],
        "record": found.get("record"),
        "reviewed": found.get("review"),
        "derived_by": "grammar",
        "validated": bool((found.get("review") or {}).get("decision") == "accepted"),
    }]


def _doc_id(state: dict[str, Any]) -> str:
    from apps.interstitial.engine import corpus
    return corpus.doc_id_of(state)
