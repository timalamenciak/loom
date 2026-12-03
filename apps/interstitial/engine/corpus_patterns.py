"""Pattern abstraction: the same finding at six levels of generality.

"Grazing increased plant diversity" and "Burning enhanced forb richness" are
different claims about different systems, with different ontology terms. They
are also one grammatical structure. A deterministic extractor has to be written
against the structure while keeping the distinctions, so each finding is
represented six ways at once, from the words it actually used to the shape it
shares with others:

| level | what it abstracts away | what it keeps |
|---|---|---|
| `surface` | nothing but the role fillers | every word, so the pattern can be read |
| `lemma` | inflection | the lexical choice (`increase` vs `enhance`) |
| `pos` | the words | the part-of-speech sequence |
| `dependency` | the words and their order | the root's voice and its argument arcs |
| `semantic_role` | the grammar | which semantic roles are present and how they relate |
| `ontology_constrained` | the language | the ontology terms the annotation selected |

The two sentences above share their `pos`, `dependency` and `semantic_role`
patterns, and differ at `surface` and `lemma` - which is exactly the
representation the brief asks for, and what `test_corpus_patterns.py` checks.

A pattern identifier is a hash of its level and its text, so sharing a pattern
is sharing an id: counting ids across a corpus is how a recurring structure
becomes visible, and `warp_cli.py patterns` does nothing more than that.

Every record says what it was built from. `inputs` lists `parser` (the
dependency analysis), `alignment` (the model's proposed semantic roles) and
`ontology` (the terms a fit selected); `validated` is true only where a person
accepted the semantic input it rests on. A `pos` pattern is a fact about a
parse. An `ontology_constrained` pattern is a claim that stands on two layers of
proposal, and says so.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Sequence

from apps.interstitial.engine import corpus, corpus_parse

PATTERN_FORMAT = "corpus-pattern/1"
PATTERN_VERSION = "corpus-patterns/1"
LEVELS = ("surface", "lemma", "pos", "dependency", "semantic_role", "ontology_constrained")

# Which inputs each level rests on, which is also the order of how much can go
# wrong in it.
LEVEL_INPUTS = {
    "surface": ("parser", "alignment"),
    "lemma": ("parser", "alignment"),
    "pos": ("parser",),
    "dependency": ("parser",),
    "semantic_role": ("alignment",),
    "ontology_constrained": ("alignment", "ontology"),
}

# The order roles are written in, so one sentence's semantic pattern can be
# compared with another's.
ROLE_ORDER = ("source_entity", "predicate", "direction", "target_entity", "quantity",
              "modality", "negation", "conditionality", "temporal_context", "spatial_context",
              "population_context", "experimental_context", "attribution")

# Arcs worth putting in a dependency signature: the ones that carry an
# argument. A determiner or a punctuation arc is not structure.
SIGNATURE_DEPS = ("nsubj", "nsubjpass", "nsubj:pass", "csubj", "dobj", "obj", "iobj", "dative",
                  "agent", "obl:agent", "attr", "acomp", "oprd", "xcomp", "ccomp", "prep",
                  "obl", "advcl", "neg", "aux", "auxpass", "aux:pass", "conj")
WORD = re.compile(r"[a-z0-9]+")


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


def pattern_id(level: str, pattern: str) -> str:
    return f"pat:{level[:4]}:{digest([level, pattern])[:12]}"


def normalize(text: str) -> str:
    return " ".join(WORD.findall((text or "").lower()))


# --- the roles, mapped onto the sentence's tokens --------------------------------------------

def slot_map(analysis: dict[str, Any],
             alignments: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Which token of the sentence belongs to which semantic role.

    A token claimed by two roles goes to the more specific one - the shorter
    span - because a role that covers half the sentence should not swallow the
    one inside it. Ties go by `ROLE_ORDER`, so the map is deterministic.
    """
    claims: dict[int, tuple[int, int, str, str]] = {}
    roles: dict[str, dict[str, Any]] = {}
    for record in alignments:
        role = record.get("role")
        if role not in ROLE_ORDER:
            continue
        for span in record.get("sentence_spans") or []:
            if span.get("start") is None:
                continue
            tokens = corpus_parse.tokens_in(analysis, span["start"], span["end"])
            if not tokens:
                continue
            width = span["end"] - span["start"]
            rank = ROLE_ORDER.index(role)
            for token in tokens:
                held = claims.get(token["i"])
                if held is None or (width, rank) < (held[0], held[1]):
                    claims[token["i"]] = (width, rank, role, record.get("alignment_id", ""))
            entry = roles.setdefault(role, {"role": role, "tokens": [], "alignment_ids": [],
                                            "text": [], "evidence_class": None,
                                            "operations": [], "status": None})
            entry["alignment_ids"].append(record.get("alignment_id"))
            entry["evidence_class"] = record.get("evidence_class")
            entry["status"] = record.get("status")
            entry["operations"] = sorted(set(entry["operations"] +
                                             list(record.get("operations") or [])))
    for index, (_, _, role, _) in sorted(claims.items()):
        roles[role]["tokens"].append(index)
    by_index = {token["i"]: token for token in analysis["tokens"]}
    for entry in roles.values():
        entry["tokens"] = sorted(set(entry["tokens"]))
        entry["text"] = " ".join(by_index[index]["text"] for index in entry["tokens"]
                                 if index in by_index)
        heads = corpus_parse.heads_of(analysis, [by_index[index] for index in entry["tokens"]
                                                 if index in by_index])
        entry["head"] = ({"i": heads[0]["i"], "text": heads[0]["text"],
                          "lemma": heads[0]["lemma"], "pos": heads[0]["pos"],
                          "dep": heads[0]["dep"]} if heads else None)
        entry["heads"] = [{"i": head["i"], "lemma": head["lemma"], "pos": head["pos"],
                           "dep": head["dep"]} for head in heads]
    return {"claims": {index: value[2] for index, value in claims.items()}, "roles": roles}


def _runs(analysis: dict[str, Any], claims: dict[int, str]) -> list[dict[str, Any]]:
    """The sentence as a sequence of role runs and plain tokens, in order."""
    out: list[dict[str, Any]] = []
    for token in analysis["tokens"]:
        role = claims.get(token["i"])
        if role and out and out[-1].get("role") == role:
            out[-1]["tokens"].append(token)
            continue
        out.append({"role": role, "tokens": [token]})
    return out


# --- the six levels --------------------------------------------------------------------------

def surface_pattern(analysis: dict[str, Any], claims: dict[int, str]) -> str:
    pieces = []
    for run in _runs(analysis, claims):
        pieces.append("{" + run["role"] + "}" if run["role"]
                      else " ".join(token["text"] for token in run["tokens"]))
    return " ".join(piece for piece in pieces if piece)


def lemma_pattern(analysis: dict[str, Any], claims: dict[int, str]) -> str:
    pieces = []
    for run in _runs(analysis, claims):
        if run["role"]:
            pieces.append("{" + run["role"] + "}")
        else:
            pieces.append(" ".join((token["lemma"] or token["text"]).lower()
                                   for token in run["tokens"]))
    return " ".join(piece for piece in pieces if piece)


def pos_pattern(analysis: dict[str, Any]) -> str:
    """The part-of-speech sequence of the sentence, roles and all.

    No role slots here on purpose: this level is a fact about the parse alone,
    so it is comparable between a sentence that has been aligned and one that
    has not.
    """
    return " ".join(token["pos"] for token in analysis["tokens"])


def dependency_pattern(analysis: dict[str, Any]) -> dict[str, Any]:
    """The root's voice and its argument arcs, as a structural signature.

    Lemmas are left out and the arcs are sorted, so two sentences that say
    different things the same way share this pattern. The sentence's own
    ordering is still in the parse; this is the level that abstracts it.
    """
    sentences = analysis.get("sentences") or []
    if not sentences:
        return {"pattern": "", "available": False, "reason": "the parse found no sentence"}
    sentence = sentences[0]
    root = sentence["root"]
    arcs = []
    for token in analysis["tokens"]:
        if token["head"] != root["i"] or token["i"] == root["i"]:
            continue
        if token["dep"] not in SIGNATURE_DEPS:
            continue
        arcs.append(f"{token['dep']}:{token['pos']}")
    signature = f"{root['pos']}/{sentence['voice']}(" + ", ".join(sorted(arcs)) + ")"
    return {"pattern": signature, "available": True,
            "root_pos": root["pos"], "voice": sentence["voice"],
            "arcs": sorted(arcs),
            "clauses": len(sentence.get("coordinated_clauses") or []),
            "negated": bool(sentence.get("negation")),
            "modal": bool(sentence.get("modals")),
            "conditional": bool(sentence.get("conditionals")),
            "comparative": bool(sentence.get("comparatives"))}


def semantic_pattern(roles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The roles present and how they relate, with nothing of the wording left."""
    if not roles:
        return {"pattern": "", "available": False,
                "reason": "this sentence has no semantic alignment"}
    present = [role for role in ROLE_ORDER if role in roles]
    core = []
    if "source_entity" in roles:
        core.append("{source_entity}")
    core.append("-[{predicate}]->" if "predicate" in roles else "-[?]->")
    if "target_entity" in roles:
        core.append("{target_entity}")
    flags = []
    for role, flag in (("negation", "negated"), ("modality", "hedged"),
                       ("conditionality", "conditional"), ("direction", "directed"),
                       ("quantity", "quantified"), ("attribution", "attributed")):
        if role in roles:
            flags.append(flag)
    contexts = [role for role in present if role.endswith("_context")]
    pattern = " ".join(core)
    if flags:
        pattern += " +" + " +".join(flags)
    if contexts:
        pattern += " @" + ",".join(contexts)
    return {"pattern": pattern, "available": True, "roles": present, "flags": flags,
            "contexts": contexts}


def ontology_terms(finding: dict[str, Any]) -> dict[str, Any]:
    """The ontology terms the annotation selected, and whether a person accepted it.

    Read from the annotation envelope's grounding - WARP or legacy CAMO - and
    never invented: a role is ontology-constrained only when a term the fit
    actually selected has a label matching it.
    """
    envelope = finding.get("annotation")
    if not isinstance(envelope, dict):
        return {"terms": [], "status": None, "validated": False,
                "reason": "this sentence has no annotation"}
    grounding = envelope.get("grounding")
    if grounding is None:
        grounding = (envelope.get("result") or {}).get("grounding") or {}
    terms = [term for term in grounding.get("selected_terms") or []
             if term.get("id") and term.get("label")]
    accepted = (envelope.get("review") or {}).get("decision") == "accepted"
    return {"terms": terms, "status": grounding.get("status"), "validated": bool(accepted),
            "reason": None if terms else "the annotation selected no ontology term"}


def ontology_pattern(roles: dict[str, dict[str, Any]],
                     grounding: dict[str, Any]) -> dict[str, Any]:
    """The semantic pattern with role fillers replaced by the terms the fit selected.

    Matching is by normalized label against the role's text or its head lemma,
    which is a documented heuristic and not a mapping anyone asserted. A role
    with no matching term keeps its role name, and a pattern with no match at
    all is reported unavailable rather than built out of nothing.
    """
    terms = grounding.get("terms") or []
    if not roles:
        return {"pattern": "", "available": False,
                "reason": "this sentence has no semantic alignment"}
    if not terms:
        return {"pattern": "", "available": False,
                "reason": grounding.get("reason") or "no ontology term was selected"}
    by_label: dict[str, dict[str, Any]] = {}
    for term in terms:
        by_label.setdefault(normalize(term["label"]), term)
    mapped, bound = {}, 0
    for role, entry in roles.items():
        candidates = [normalize(entry.get("text") or "")]
        head = entry.get("head") or {}
        if head.get("lemma"):
            candidates.append(normalize(head["lemma"]))
        term = next((by_label[key] for key in candidates if key in by_label), None)
        if term is None:
            term = next((value for key, value in by_label.items()
                         if key and any(key in candidate for candidate in candidates if candidate)),
                        None)
        if term is not None:
            mapped[role] = {"id": term["id"], "label": term["label"]}
            bound += 1
    if not bound:
        return {"pattern": "", "available": False,
                "reason": "no selected term matched a role's wording"}
    core = []
    for role in ("source_entity", "predicate", "target_entity"):
        if role not in roles:
            continue
        found = mapped.get(role)
        core.append(found["id"] if found else "{" + role + "}")
    pattern = " -> ".join(core) if core else ""
    return {"pattern": pattern, "available": bool(pattern), "terms": mapped,
            "bound_roles": bound, "grounding_status": grounding.get("status"),
            "reason": None if pattern else "no core role could be bound"}


# --- the records -------------------------------------------------------------------------------

def patterns_for(state: dict[str, Any], directory: Path,
                 finding: dict[str, Any]) -> list[dict[str, Any]]:
    """All six representations of one finding, each with what it was built from."""
    directory = Path(directory)
    analysis = corpus_parse.load_sentence_analysis(state, directory, finding["finding_id"])
    if analysis is None:
        return []
    found = finding.get("alignments")
    alignments = (found.get("alignments") or []) if isinstance(found, dict) else []
    reviewed = (found.get("review") or {}).get("decision") == "accepted" \
        if isinstance(found, dict) else False
    mapped = slot_map(analysis, alignments)
    claims, roles = mapped["claims"], mapped["roles"]
    grounding = ontology_terms(finding)
    provenance = {"patterns": PATTERN_VERSION, "parse": analysis.get("parser_key"),
                  "parser": (analysis.get("provenance") or {}).get("model_name"),
                  "model_version": (analysis.get("provenance") or {}).get("model_version"),
                  "alignment": (found or {}).get("version") if isinstance(found, dict) else None,
                  "alignment_prompt": ((found or {}).get("prompt") or {}).get("id")
                  if isinstance(found, dict) else None}
    doc_id = corpus.doc_id_of(state)
    sentence_id = corpus.sentence_id(doc_id, finding.get("run_id") or "",
                                     finding["finding_id"])
    shared = {"format": PATTERN_FORMAT, "doc_id": doc_id, "paper_id": state.get("id"),
              "finding_id": finding["finding_id"], "sentence_id": sentence_id,
              "sentence": finding.get("sentence"),
              "sentence_revision": finding.get("revision", 0), "provenance": provenance}

    def record(level: str, pattern: str, *, available: bool = True, reason: str | None = None,
               validated: bool = False, **extra: Any) -> dict[str, Any]:
        return {**shared, "level": level, "pattern": pattern,
                "pattern_id": pattern_id(level, pattern) if available and pattern else None,
                "available": bool(available and pattern), "reason": reason,
                "inputs": list(LEVEL_INPUTS[level]), "derived_by": "parser"
                if LEVEL_INPUTS[level] == ("parser",) else "parser+alignment",
                "validated": bool(validated), **extra}

    out = [
        record("surface", surface_pattern(analysis, claims),
               available=bool(alignments), validated=reviewed,
               reason=None if alignments else "this sentence has no semantic alignment",
               slots=sorted(roles)),
        record("lemma", lemma_pattern(analysis, claims),
               available=bool(alignments), validated=reviewed,
               reason=None if alignments else "this sentence has no semantic alignment",
               slots=sorted(roles)),
        record("pos", pos_pattern(analysis), validated=False,
               tokens=len(analysis["tokens"])),
    ]
    dependency = dependency_pattern(analysis)
    out.append(record("dependency", dependency["pattern"],
                      available=dependency["available"], reason=dependency.get("reason"),
                      **{key: dependency[key] for key in
                         ("root_pos", "voice", "arcs", "clauses", "negated", "modal",
                          "conditional", "comparative") if key in dependency}))
    semantic = semantic_pattern(roles)
    out.append(record("semantic_role", semantic["pattern"], available=semantic["available"],
                      reason=semantic.get("reason"), validated=reviewed,
                      roles={role: {"tokens": entry["tokens"], "text": entry["text"],
                                    "head": entry["head"],
                                    "evidence_class": entry["evidence_class"],
                                    "operations": entry["operations"]}
                             for role, entry in roles.items()},
                      flags=semantic.get("flags", []), contexts=semantic.get("contexts", [])))
    ontology = ontology_pattern(roles, grounding)
    out.append(record("ontology_constrained", ontology["pattern"],
                      available=ontology["available"], reason=ontology.get("reason"),
                      validated=bool(reviewed and grounding["validated"]),
                      terms=ontology.get("terms", {}),
                      bound_roles=ontology.get("bound_roles", 0),
                      grounding_status=grounding.get("status")))
    return out


def records_for(state: dict[str, Any], directory: Path) -> list[dict[str, Any]]:
    """Every pattern of every sentence of one paper, for the export."""
    out = []
    for finding in state.get("findings") or []:
        out += patterns_for(state, Path(directory), finding)
    return out


def recurring(records: Iterable[dict[str, Any]], *, level: str | None = None,
              minimum: int = 2) -> list[dict[str, Any]]:
    """The patterns that recur, most frequent first: the point of the exercise.

    One entry per shared pattern id, with the sentences that share it. A
    structure that appears twenty times across a corpus is a candidate for an
    executable rule; one that appears once is a sentence.
    """
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        if not record.get("available") or not record.get("pattern_id"):
            continue
        if level is not None and record["level"] != level:
            continue
        key = (record["level"], record["pattern_id"])
        entry = groups.setdefault(key, {"level": record["level"],
                                        "pattern_id": record["pattern_id"],
                                        "pattern": record["pattern"], "count": 0,
                                        "findings": [], "sentences": [],
                                        "validated": 0})
        entry["count"] += 1
        entry["findings"].append(f"{record.get('paper_id', '')[:8]}/{record['finding_id']}")
        if len(entry["sentences"]) < 3:
            entry["sentences"].append(record.get("sentence"))
        entry["validated"] += bool(record.get("validated"))
    found = [entry for entry in groups.values() if entry["count"] >= minimum]
    return sorted(found, key=lambda entry: (-entry["count"], entry["level"], entry["pattern"]))
