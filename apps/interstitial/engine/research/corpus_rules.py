"""Executable extraction rules: a declarative language, and what runs it.

The experiment this subsystem exists for is whether parts of scientific
knowledge extraction can be formalised into transparent, reusable,
deterministic procedures - and if so, which parts. Reducing model calls is a
by-product, not the goal: a rule that is fast and wrong is worse than no rule,
so correctness, semantic fidelity, reproducibility and inspectability come
first everywhere in this module.

A rule is **data, not code**. It is a declarative document - lexical and lemma
constraints, part-of-speech constraints, dependency patterns, role assignments,
predicate normalization, ontology and entity-type constraints, contextual
constraints, negation and modality handling, exclusion conditions, and output
templates - which a person can read, edit and argue with. There is deliberately
no generated Python: a rule library you cannot review is not inspectable, and
an induced program you cannot read is not transparent.

A rule's output is a **controlled sentence** (`corpus_cnl.py`). That is what
makes the whole path deterministic and checkable: the rule produces controlled
text, the grammar decides whether it is well formed, the typed record says what
it claims, and the adapter converts it into WARP. A rule that produces
something the grammar refuses has failed, loudly, at the point of failure.

Three things this module will not do:

- **Guess.** A rule that does not match abstains. Several rules that disagree
  abstain and record the conflict. A passage with no matching rule is recorded
  as *not covered*, which is a different fact from a passage confirmed to hold
  no finding, and the two are never merged.
- **Promote itself.** A rule's status moves `proposed -> experimental ->
  validated` only by an explicit call, with a reason and an author, and never as
  a side effect of being induced or of passing a test.
- **Need a model.** Nothing here imports one. An LLM may *propose* a rule and
  may be a fallback in the hybrid pipeline; execution, testing and evaluation
  never touch one.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Sequence

from apps.interstitial.engine import corpus_align, corpus_cnl, corpus_parse

RULES_VERSION = "corpus-rules/1"
RULE_FORMAT = "corpus-rule/1"
LIBRARY_FORMAT = "corpus-rule-library/1"
MATCH_FORMAT = "corpus-rule-match/1"
EXTRACTION_FORMAT = "corpus-rule-extraction/1"

# A rule's life. Only an explicit call moves it, and only forward or to
# rejected: a rule does not promote itself by passing a test.
STATUSES = ("proposed", "experimental", "validated", "deprecated", "rejected")
PROMOTABLE = {"proposed": ("experimental", "rejected"),
              "experimental": ("validated", "rejected", "proposed"),
              "validated": ("deprecated", "experimental"),
              "deprecated": ("experimental", "rejected"),
              "rejected": ("proposed",)}
# What a rule may be written by. `induced` is this module's own template
# induction; `llm` is allowed for a proposal and nothing else.
AUTHORS = ("human", "induced", "llm")

# The extraction pathway a finding came from, kept on every candidate.
PATHWAYS = ("rule", "llm", "rule+llm")
MODES = ("llm-only", "rule-only", "rule-first", "parallel")

# Why a rule, or the whole pipeline, declined to produce anything.
ABSTENTIONS = ("no_rule_matched", "conflict", "invalid_output", "excluded",
               "constraint_unmet", "no_parse")


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


def now() -> str:
    from apps.interstitial.engine import review_state
    return review_state.now()


# --- the rule document -----------------------------------------------------------------------

# The declarative schema, as data so it can be printed, exported and validated
# against. Every key is optional unless `required` says otherwise: a rule that
# constrains little matches much, which is a property of the rule and not of
# the language.
SCHEMA: dict[str, Any] = {
    "format": RULE_FORMAT,
    "version": RULES_VERSION,
    "required": ["rule_id", "version", "name", "status", "match", "assign", "output"],
    "fields": {
        "rule_id": "a persistent identifier, stable across every version of the rule",
        "version": "an integer, raised by every revision; earlier versions are kept",
        "name": "what a person calls it",
        "status": f"one of {', '.join(STATUSES)}",
        "pattern_families": "the discovered families this rule was written for "
                            "(corpus_discover.py)",
        "match": "the conditions on the parsed sentence (below)",
        "assign": "which matched token becomes which semantic role",
        "predicate": "how the matched predicate is normalized to the registry",
        "modality": "how modality and negation are read off the parse",
        "output": "the templates that build the controlled sentence and the readable one",
        "provenance": "where the rule came from and what has happened to it (below)",
        "notes": "anything a reader should know",
    },
    "match": {
        "voice": "active, passive, or omitted for either",
        "root": "constraints on the sentence's root token: pos, tag, lemma, lemma_prefix",
        "dependency": "a list of arcs: {from, dep, pos, lemma, bind, optional}; `from` is "
                      "`root` or another arc's `bind`",
        "require": "flags that must hold: negation, modal, conditional, comparative, "
                   "coordinated",
        "exclude": "conditions that must not hold: lemma_anywhere, dep_present, "
                   "pos_present, text_matches",
        "entity": "per binding: entity_types and ontology_prefixes, checked against the "
                  "groundings a binding carries",
        "context": "per binding or arc: contextual constraints on what must accompany a match",
    },
    "provenance": {
        "author": f"one of {', '.join(AUTHORS)}",
        "author_name": "the person or the model that wrote it",
        "generation_method": "how it was written: by hand, by template induction, by a model",
        "created": "when the first version was written",
        "revisions": "every change, with its author, time and reason",
        "source_examples": "the findings the rule was induced or written from",
        "positive_examples": "sentence ids the rule is expected to match",
        "negative_examples": "sentence ids the rule must not match",
        "validation": "the evaluation results recorded against this version",
        "known_failures": "cases the rule is known to get wrong, with what happens",
        "status_history": "every status change, with its reason",
    },
}

# Flags a rule may require of a parsed sentence, read straight off the parse.
FLAGS = ("negation", "modal", "conditional", "comparative", "coordinated")


def new_rule(rule_id: str, name: str, *, match: dict[str, Any], assign: dict[str, Any],
             output: dict[str, Any], predicate: dict[str, Any] | None = None,
             modality: dict[str, Any] | None = None,
             pattern_families: Sequence[str] = (), author: str = "human",
             author_name: str = "local author", generation_method: str = "written by hand",
             source_examples: Sequence[str] = (), positive_examples: Sequence[str] = (),
             negative_examples: Sequence[str] = (), notes: str | None = None) -> dict[str, Any]:
    """A rule document at version 1, in `proposed` status. Nothing is promoted here."""
    if author not in AUTHORS:
        raise ValueError(f"author must be one of {AUTHORS}")
    return {
        "format": RULE_FORMAT, "rules_version": RULES_VERSION,
        "rule_id": rule_id, "version": 1, "name": name, "status": "proposed",
        "pattern_families": list(pattern_families),
        "match": copy.deepcopy(match), "assign": copy.deepcopy(assign),
        "predicate": copy.deepcopy(predicate or {}),
        "modality": copy.deepcopy(modality or {"from": "parse", "default": "OBSERVED"}),
        "output": copy.deepcopy(output),
        "notes": notes,
        "provenance": {
            "author": author, "author_name": author_name,
            "generation_method": generation_method, "created": now(),
            "source_examples": list(source_examples),
            "positive_examples": list(positive_examples),
            "negative_examples": list(negative_examples),
            "revisions": [{"at": now(), "version": 1, "author": author,
                           "author_name": author_name, "reason": "created"}],
            "status_history": [{"at": now(), "status": "proposed", "by": author_name,
                                "reason": "created"}],
            "validation": [], "known_failures": [],
        },
    }


def validate_rule(rule: dict[str, Any]) -> list[str]:
    """Check a rule document against the schema. Returns readable problems."""
    problems: list[str] = []
    for key in SCHEMA["required"]:
        if not rule.get(key):
            problems.append(f"{key} is required")
    if rule.get("status") not in STATUSES:
        problems.append(f"status must be one of {', '.join(STATUSES)}, not "
                        f"{rule.get('status')!r}")
    if not isinstance(rule.get("version"), int) or rule.get("version", 0) < 1:
        problems.append("version must be an integer of 1 or more")
    match = rule.get("match") or {}
    if match.get("voice") not in (None, "active", "passive"):
        problems.append("match.voice must be active, passive or absent")
    binds = {"root"}
    for index, arc in enumerate(match.get("dependency") or []):
        if not arc.get("dep"):
            problems.append(f"match.dependency[{index}] needs a dep")
        source = arc.get("from", "root")
        if source not in binds:
            problems.append(f"match.dependency[{index}].from refers to {source!r}, which no "
                            "earlier arc binds")
        if arc.get("bind"):
            binds.add(arc["bind"])
    for flag in (match.get("require") or {}):
        if flag not in FLAGS:
            problems.append(f"match.require.{flag} is not a flag ({', '.join(FLAGS)})")
    for role, assignment in (rule.get("assign") or {}).items():
        if role not in corpus_align.ROLES and role != "predicate":
            problems.append(f"assign.{role} is not a semantic role of "
                            f"{corpus_align.ALIGNMENT_FORMAT} "
                            f"({', '.join(sorted(corpus_align.ROLES))})")
        source = (assignment or {}).get("from")
        if source not in binds:
            problems.append(f"assign.{role}.from refers to {source!r}, which nothing binds")
        if (assignment or {}).get("span") not in (None, "token", "subtree", "phrase"):
            problems.append(f"assign.{role}.span must be token, subtree or phrase")
    normalized = (rule.get("predicate") or {}).get("normalize")
    mapping = (rule.get("predicate") or {}).get("by") or {}
    names = ([normalized] if normalized else []) + [
        value for table in mapping.values() for value in table.values()]
    for name in names:
        if name not in corpus_cnl.REGISTRY:
            problems.append(f"predicate {name!r} is not in {corpus_cnl.REGISTRY_VERSION}")
    if not normalized and not mapping:
        problems.append("predicate needs either a normalize value or a by table")
    modality = (rule.get("modality") or {}).get("default")
    if modality and modality not in corpus_cnl.MODALITIES:
        problems.append(f"modality.default {modality!r} is not a modality of the registry")
    output = rule.get("output") or {}
    if not output.get("controlled_sentence"):
        problems.append("output.controlled_sentence is required: a rule's result is a "
                        "controlled sentence")
    for key in (context.get("key") for context in output.get("contexts") or []):
        if key not in corpus_cnl.CONTEXT_KEYS:
            problems.append(f"output context key {key!r} is not in the controlled language")
    provenance = rule.get("provenance") or {}
    if provenance.get("author") not in AUTHORS:
        problems.append(f"provenance.author must be one of {', '.join(AUTHORS)}")
    return problems


def revise(rule: dict[str, Any], changes: dict[str, Any], *, by: str, reason: str,
           author: str = "human") -> dict[str, Any]:
    """A new version of a rule, with the old one's history kept.

    Returns a copy: the caller decides what to do with it, and the library
    keeps every version rather than mutating one in place.
    """
    if author not in AUTHORS:
        raise ValueError(f"author must be one of {AUTHORS}")
    out = copy.deepcopy(rule)
    for key, value in changes.items():
        if key in ("rule_id", "version", "provenance"):
            raise ValueError(f"{key} cannot be changed by a revision")
        out[key] = copy.deepcopy(value)
    out["version"] = rule["version"] + 1
    out["provenance"]["revisions"].append({"at": now(), "version": out["version"],
                                           "author": author, "author_name": by,
                                           "reason": reason,
                                           "changed": sorted(changes)})
    return out


def set_status(rule: dict[str, Any], status: str, *, by: str, reason: str) -> dict[str, Any]:
    """Move a rule's status explicitly. Never a side effect of anything else."""
    current = str(rule.get("status"))
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    if status not in PROMOTABLE.get(current, ()):
        raise ValueError(f"a {current} rule cannot become {status}; allowed: "
                         f"{', '.join(PROMOTABLE.get(current, ()))}")
    out = copy.deepcopy(rule)
    out["status"] = status
    out["provenance"]["status_history"].append({"at": now(), "status": status, "by": by,
                                                "reason": reason,
                                                "from": current, "version": rule["version"]})
    return out


def record_validation(rule: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Attach an evaluation result to the version it was measured on."""
    out = copy.deepcopy(rule)
    out["provenance"]["validation"].append({"at": now(), "version": rule["version"],
                                            **copy.deepcopy(result)})
    return out


def record_failure(rule: dict[str, Any], *, case: str, expected: str, produced: str,
                   by: str = "evaluation") -> dict[str, Any]:
    """Record a case the rule is known to get wrong, as part of the rule."""
    out = copy.deepcopy(rule)
    out["provenance"]["known_failures"].append({"at": now(), "version": rule["version"],
                                                "case": case, "expected": expected,
                                                "produced": produced, "by": by})
    return out


# --- the library -----------------------------------------------------------------------------------

def new_library(name: str = "default") -> dict[str, Any]:
    return {"format": LIBRARY_FORMAT, "rules_version": RULES_VERSION, "name": name,
            "library_version": 1, "created": now(), "rules": {}, "history": []}


def add(library: dict[str, Any], rule: dict[str, Any]) -> dict[str, Any]:
    """Add or replace a rule, keeping every earlier version of it."""
    problems = validate_rule(rule)
    if problems:
        raise ValueError("this rule does not validate: " + "; ".join(problems))
    entry = library["rules"].setdefault(rule["rule_id"], {"rule_id": rule["rule_id"],
                                                          "versions": []})
    entry["versions"].append(copy.deepcopy(rule))
    entry["current"] = rule["version"]
    library["library_version"] += 1
    library["history"].append({"at": now(), "action": "added", "rule_id": rule["rule_id"],
                               "version": rule["version"], "status": rule["status"]})
    return library


def current(library: dict[str, Any], rule_id: str) -> dict[str, Any] | None:
    entry = library["rules"].get(rule_id)
    if not entry:
        return None
    return next((rule for rule in reversed(entry["versions"])
                 if rule["version"] == entry["current"]), None)


def rules_of(library: dict[str, Any], *,
             statuses: Sequence[str] = ("validated",)) -> list[dict[str, Any]]:
    """The current version of every rule in the given statuses.

    The default is `validated` only, because that is what the hybrid pipeline
    should run: an experimental rule is for evaluation, not for production.
    """
    out = []
    for rule_id in sorted(library["rules"]):
        rule = current(library, rule_id)
        if rule and rule["status"] in statuses:
            out.append(rule)
    return out


def load_library(path: Path | str) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        return new_library(path.stem)
    text = path.read_text(encoding="utf-8")
    if path.suffix in (".yaml", ".yml"):
        import yaml
        return yaml.safe_load(text)
    return json.loads(text)


def save_library(path: Path | str, library: dict[str, Any]) -> None:
    """Write the library. YAML by extension, because a rule is meant to be read."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix in (".yaml", ".yml"):
        import yaml
        path.write_text(yaml.safe_dump(library, sort_keys=False, allow_unicode=True),
                        encoding="utf-8")
    else:
        path.write_text(json.dumps(library, ensure_ascii=False, indent=2), encoding="utf-8")


def readable(rule: dict[str, Any]) -> str:
    """One rule as plain text, because inspectable has to mean something.

    The YAML form is already readable, but it is still a document to be
    decoded. This says the same thing as sentences: what the rule looks for,
    what it assigns, what it refuses, and what is known about it. A reviewer
    deciding whether to promote a rule reads this.
    """
    criteria = rule.get("match") or {}
    provenance = rule.get("provenance") or {}
    lines = [f"{rule['rule_id']} v{rule['version']}  [{rule['status']}]  {rule['name']}"]
    if rule.get("pattern_families"):
        lines.append(f"families: {', '.join(rule['pattern_families'])}")
    lines.append("")
    lines.append("It matches a sentence where:")
    if criteria.get("voice"):
        lines.append(f"  - the voice is {criteria['voice']}")
    root_criteria = criteria.get("root") or {}
    if root_criteria:
        parts = []
        if root_criteria.get("pos"):
            parts.append("is " + " or ".join(root_criteria["pos"]))
        if root_criteria.get("lemma"):
            parts.append("has lemma " + " or ".join(root_criteria["lemma"]))
        if root_criteria.get("lemma_prefix"):
            parts.append("has a lemma starting " + " or ".join(root_criteria["lemma_prefix"]))
        if root_criteria.get("tag"):
            parts.append("is tagged " + " or ".join(root_criteria["tag"]))
        lines.append("  - the root " + ", and ".join(parts or ["is anything"]))
    for arc in criteria.get("dependency") or []:
        detail = f"  - {arc.get('from', 'root')} has a {arc['dep']}"
        if arc.get("pos"):
            detail += " that is " + " or ".join(arc["pos"])
        if arc.get("lemma"):
            detail += " with lemma " + " or ".join(arc["lemma"])
        if arc.get("bind"):
            detail += f", bound as {arc['bind']}"
        if arc.get("optional"):
            detail += " (optional)"
        lines.append(detail)
    for flag, wanted in (criteria.get("require") or {}).items():
        lines.append(f"  - {flag} is {bool(wanted)}")
    for bind, constraint in (criteria.get("entity") or {}).items():
        if constraint.get("ontology_prefixes"):
            lines.append(f"  - {bind} is grounded in "
                         + " or ".join(constraint["ontology_prefixes"])
                         + " (it abstains rather than inventing one)")
        if constraint.get("entity_types"):
            lines.append(f"  - {bind} is a "
                         + " or a ".join(constraint["entity_types"]))
    if criteria.get("exclude"):
        lines.append("")
        lines.append("It refuses to match when:")
        for condition in criteria["exclude"]:
            for key, value in condition.items():
                shown = ", ".join(value) if isinstance(value, (list, tuple)) else value
                lines.append(f"  - {key}: {shown}")
    lines.append("")
    lines.append("It then assigns:")
    for role, assignment in (rule.get("assign") or {}).items():
        lines.append(f"  - {role} <- the {assignment.get('span', 'token')} of "
                     f"{assignment.get('from')}")
    predicate = rule.get("predicate") or {}
    if predicate.get("normalize"):
        lines.append(f"  - predicate <- always {predicate['normalize']}")
    for field, table in (predicate.get("by") or {}).items():
        for key, name in sorted(table.items()):
            lines.append(f"  - predicate <- {name} when the "
                         f"{predicate.get('from', 'root')} {field} is {key!r}")
    modality = rule.get("modality") or {}
    lines.append(f"  - modality <- {modality.get('from', 'parse')}"
                 + (f", {modality['default']} when the parse has no modal"
                    if modality.get("default") else ""))
    lines.append("")
    lines.append("Where it came from:")
    lines.append(f"  - {provenance.get('author')}"
                 + (f" ({provenance['author_name']})" if provenance.get("author_name") else "")
                 + f", {provenance.get('created')}")
    if provenance.get("generation_method"):
        lines.append(f"  - {provenance['generation_method']}")
    if provenance.get("source_examples"):
        lines.append(f"  - induced or written from "
                     f"{len(provenance['source_examples'])} finding(s): "
                     + ", ".join(provenance["source_examples"][:4])
                     + (", ..." if len(provenance["source_examples"]) > 4 else ""))
    for entry in provenance.get("revisions") or []:
        lines.append(f"  - v{entry.get('version')} {entry.get('reason')} "
                     f"({entry.get('author_name') or entry.get('author')}, "
                     f"{entry.get('at')})")
    for entry in provenance.get("status_history") or []:
        lines.append(f"  - {entry.get('from') or 'new'} -> {entry.get('status')}: "
                     f"{entry.get('reason')} ({entry.get('by')})")
    lines.append("")
    if provenance.get("validation"):
        lines.append("What has been measured:")
        for entry in provenance["validation"]:
            lines.append(f"  - v{entry.get('version')} on {entry.get('partition')}: "
                         + ", ".join(f"{key} {value}" for key, value in sorted(entry.items())
                                     if key not in ("version", "partition", "at", "format")))
    else:
        lines.append("What has been measured: nothing. This rule has never been evaluated.")
    if provenance.get("known_failures"):
        lines.append("")
        lines.append("Known failures:")
        for entry in provenance["known_failures"]:
            lines.append(f"  - {entry.get('case')}: expected {entry.get('expected')}, "
                         f"produced {entry.get('produced')}"
                         + (f" ({entry['note']})" if entry.get("note") else ""))
    induction = rule.get("induction") or {}
    if induction.get("refusals"):
        lines.append("")
        lines.append("What the induction refused to do:")
        for reason in induction["refusals"]:
            lines.append(f"  - {reason}")
    if rule.get("notes"):
        lines.append("")
        lines.append(f"Notes: {rule['notes']}")
    return "\n".join(lines)


def library_provenance(library: dict[str, Any]) -> dict[str, Any]:
    counts: dict[str, int] = {status: 0 for status in STATUSES}
    for rule_id in library["rules"]:
        rule = current(library, rule_id)
        if rule:
            counts[rule["status"]] = counts.get(rule["status"], 0) + 1
    return {"name": library.get("name"), "library_version": library.get("library_version"),
            "rules": len(library["rules"]), "by_status": counts,
            "rules_version": RULES_VERSION, "digest": digest(
                sorted((rule_id, (current(library, rule_id) or {}).get("version"))
                       for rule_id in library["rules"]))[:16]}


# --- matching --------------------------------------------------------------------------------------------

def _tokens_of(analysis: dict[str, Any], sentence: dict[str, Any]) -> dict[int, dict[str, Any]]:
    wanted = set(sentence.get("tokens") or [])
    return {token["i"]: token for token in analysis["tokens"] if token["i"] in wanted}


def _constrained(token: dict[str, Any], constraint: dict[str, Any]) -> bool:
    """Whether one token satisfies one set of lexical, lemma and tag constraints."""
    for key, field in (("pos", "pos"), ("tag", "tag"), ("dep", "dep")):
        allowed = constraint.get(key)
        if allowed and token.get(field) not in allowed:
            return False
    lemmas = constraint.get("lemma")
    if lemmas and (token.get("lemma") or "").lower() not in {value.lower()
                                                             for value in lemmas}:
        return False
    text = constraint.get("text")
    if text and (token.get("text") or "") not in text:
        return False
    prefix = constraint.get("lemma_prefix")
    if prefix and not any((token.get("lemma") or "").lower().startswith(value.lower())
                          for value in prefix):
        return False
    return True


def _flags(sentence: dict[str, Any]) -> dict[str, bool]:
    return {"negation": bool(sentence.get("negation")),
            "modal": bool(sentence.get("modals")),
            "conditional": bool(sentence.get("conditionals")),
            "comparative": bool(sentence.get("comparatives")),
            "coordinated": bool(sentence.get("coordinated_clauses"))}


def _excluded(rule: dict[str, Any], analysis: dict[str, Any], sentence: dict[str, Any],
              tokens: dict[int, dict[str, Any]]) -> list[str]:
    """Every exclusion condition the sentence trips, in the rule's own terms."""
    tripped = []
    for condition in (rule["match"].get("exclude") or []):
        lemmas = {value.lower() for value in condition.get("lemma_anywhere") or []}
        if lemmas & {(token.get("lemma") or "").lower() for token in tokens.values()}:
            tripped.append(f"lemma_anywhere:{','.join(sorted(lemmas))}")
        deps = set(condition.get("dep_present") or [])
        if deps & {token.get("dep") for token in tokens.values()}:
            tripped.append(f"dep_present:{','.join(sorted(deps))}")
        parts = set(condition.get("pos_present") or [])
        if parts & {token.get("pos") for token in tokens.values()}:
            tripped.append(f"pos_present:{','.join(sorted(parts))}")
        pattern = condition.get("text_matches")
        if pattern and re.search(pattern, sentence.get("text") or "", re.IGNORECASE):
            tripped.append(f"text_matches:{pattern}")
    return tripped


def match(rule: dict[str, Any], analysis: dict[str, Any], sentence: dict[str, Any], *,
          groundings: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run one rule against one parsed sentence. Returns why, either way.

    A match is never partial: every arc the rule requires must bind, every flag
    must hold and no exclusion may trip. What it returns says which condition
    failed, so a rule that never fires can be debugged rather than guessed at.
    """
    result: dict[str, Any] = {"format": MATCH_FORMAT, "rule_id": rule["rule_id"],
                              "rule_version": rule["version"], "matched": False,
                              "bindings": {}, "reasons": [],
                              "sentence_id": sentence.get("sentence_id")}
    tokens = _tokens_of(analysis, sentence)
    if not tokens:
        result["reasons"].append("the sentence has no tokens in this analysis")
        return result
    criteria = rule["match"]
    voice = criteria.get("voice")
    if voice and sentence.get("voice") != voice:
        result["reasons"].append(f"voice is {sentence.get('voice')}, not {voice}")
        return result
    flags = _flags(sentence)
    for flag, wanted in (criteria.get("require") or {}).items():
        if flags.get(flag) is not bool(wanted):
            result["reasons"].append(f"{flag} is {flags.get(flag)}, not {bool(wanted)}")
            return result
    root_index = (sentence.get("root") or {}).get("i")
    root = tokens.get(root_index) if root_index is not None else None
    if root is None:
        result["reasons"].append("the sentence's root is not in this analysis")
        return result
    if criteria.get("root") and not _constrained(root, criteria["root"]):
        result["reasons"].append("the root does not satisfy match.root")
        return result
    bindings: dict[str, dict[str, Any]] = {"root": root}
    for arc in criteria.get("dependency") or []:
        anchor = bindings.get(arc.get("from", "root"))
        if anchor is None:
            if arc.get("optional"):
                continue
            result["reasons"].append(f"nothing bound {arc.get('from', 'root')!r}")
            return result
        found = [token for token in tokens.values()
                 if token.get("head") == anchor["i"] and token["i"] != anchor["i"]
                 and token.get("dep") == arc["dep"] and _constrained(token, arc)]
        if not found:
            if arc.get("optional"):
                continue
            result["reasons"].append(
                f"no {arc['dep']} of {arc.get('from', 'root')} satisfies the arc")
            return result
        if len(found) > 1 and not arc.get("first"):
            # Two candidates and no rule to choose between them is an ambiguity,
            # not a match: abstaining here is the whole point of the subsystem.
            result["reasons"].append(
                f"{len(found)} tokens satisfy the {arc['dep']} arc; the rule does not say "
                "which, so it abstains")
            result["ambiguous"] = True
            return result
        if arc.get("bind"):
            bindings[arc["bind"]] = found[0]
    tripped = _excluded(rule, analysis, sentence, tokens)
    if tripped:
        result["reasons"] += [f"excluded by {condition}" for condition in tripped]
        result["excluded"] = True
        return result
    entity = criteria.get("entity") or {}
    for bind, constraint in entity.items():
        token = bindings.get(bind)
        if token is None:
            result["reasons"].append(f"entity constraint names {bind!r}, which nothing bound")
            return result
        grounding = (groundings or {}).get(bind) or {}
        prefixes = constraint.get("ontology_prefixes")
        identifier = grounding.get("identifier")
        if prefixes:
            if not identifier:
                result["reasons"].append(
                    f"{bind} needs a grounding with one of {', '.join(prefixes)} and has none; "
                    "the rule abstains rather than inventing one")
                return result
            if identifier.split(":")[0] not in prefixes:
                result["reasons"].append(f"{bind}'s grounding {identifier} is not one of "
                                         f"{', '.join(prefixes)}")
                return result
        kinds = constraint.get("entity_types")
        if kinds and grounding.get("entity_type") not in kinds:
            result["reasons"].append(f"{bind}'s entity type "
                                     f"{grounding.get('entity_type')!r} is not one of "
                                     f"{', '.join(kinds)}")
            return result
    result["matched"] = True
    result["bindings"] = {name: {"i": token["i"], "text": token["text"],
                                 "lemma": token["lemma"], "pos": token["pos"],
                                 "dep": token["dep"], "start": token["start"],
                                 "end": token["end"]}
                          for name, token in bindings.items()}
    return result


# --- building the output ----------------------------------------------------------------------------------

def _span_text(analysis: dict[str, Any], token: dict[str, Any], span: str) -> str:
    """The text a role assignment selects: one token, or its whole subtree."""
    if span in (None, "token"):
        return token["text"]
    indices = corpus_parse.subtree_of(analysis, token["i"])
    by_index = {item["i"]: item for item in analysis["tokens"]}
    chosen = [by_index[index] for index in indices if index in by_index
              and not by_index[index].get("is_punct")]
    return " ".join(item["text"] for item in chosen)


def _predicate_of(rule: dict[str, Any], bindings: dict[str, Any]) -> tuple[str | None, str]:
    """The registry predicate this match normalizes to, and how it was decided."""
    specification = rule.get("predicate") or {}
    fixed = specification.get("normalize")
    if fixed:
        return fixed, f"normalize: {fixed}"
    for field, table in (specification.get("by") or {}).items():
        anchor = bindings.get(specification.get("from", "root")) or {}
        value = (anchor.get(field) or "").lower()
        for key, name in table.items():
            if key.lower() == value:
                return name, f"by {field} {value!r} -> {name}"
    return None, "no predicate rule applied"


def _modality_of(rule: dict[str, Any], sentence: dict[str, Any]) -> tuple[str, bool, str]:
    """Modality and negation, read off the parse unless the rule overrides it."""
    specification = rule.get("modality") or {}
    negated = bool(sentence.get("negation")) if specification.get("negation", "parse") == \
        "parse" else bool(specification.get("negation"))
    if specification.get("from") == "fixed" and specification.get("value"):
        return specification["value"], negated, "fixed by the rule"
    modals = {(modal.get("lemma") or "").lower() for modal in sentence.get("modals") or []}
    for lemma, token in (("may", "MAY"), ("might", "MAY"), ("could", "MAY"),
                         ("should", "LIKELY"), ("would", "LIKELY")):
        if lemma in modals:
            return token, negated, f"the modal {lemma!r} in the parse"
    default = specification.get("default") or "OBSERVED"
    return default, negated, "the rule's default, no modal in the parse"


def build(rule: dict[str, Any], analysis: dict[str, Any], sentence: dict[str, Any],
          matched: dict[str, Any]) -> dict[str, Any]:
    """Turn a match into a controlled sentence, and parse it to check it.

    The rule's own output is text; the grammar decides whether that text is a
    controlled sentence. A template that produces something the grammar refuses
    is a rule failure, reported here with the parser's own message.
    """
    bindings = matched["bindings"]
    roles: dict[str, str] = {}
    for role, assignment in (rule.get("assign") or {}).items():
        token = bindings.get(assignment.get("from"))
        if token is None:
            continue
        full = next((item for item in analysis["tokens"] if item["i"] == token["i"]), None)
        roles[role] = _span_text(analysis, full or token, assignment.get("span"))
    predicate, predicate_reason = _predicate_of(rule, bindings)
    modality, negated, modality_reason = _modality_of(rule, sentence)
    contexts: list[tuple[str, str]] = []
    for specification in (rule.get("output") or {}).get("contexts") or []:
        key = specification.get("key")
        bind = specification.get("from")
        token = bindings.get(bind) if bind else None
        if token is None:
            if not specification.get("optional", True):
                return {"built": False, "reason": f"the {key} context needs {bind!r}, which "
                                                  "nothing bound"}
            continue
        full = next((item for item in analysis["tokens"] if item["i"] == token["i"]), None)
        contexts.append((key, _span_text(analysis, full or token,
                                         specification.get("span", "subtree"))))
    if predicate is None:
        return {"built": False, "reason": predicate_reason,
                "abstention": "constraint_unmet"}
    for role in ("source_entity", "target_entity"):
        if not roles.get(role):
            return {"built": False, "abstention": "constraint_unmet",
                    "reason": f"the rule assigned nothing to {role}"}
    pieces = [f"[{roles['source_entity']}]", modality]
    if negated:
        pieces.append("NOT")
    pieces += [predicate, f"[{roles['target_entity']}]"]
    for key in corpus_cnl.CONTEXT_ORDER:
        for context_key, text in contexts:
            if context_key == key and text:
                pieces.append(f"{key} [{text}]")
    controlled = " ".join(pieces) + " ."
    parsed = corpus_cnl.parse(controlled)
    readable = (rule.get("output") or {}).get("sentence")
    if readable:
        for role, text in roles.items():
            readable = readable.replace("{" + role + "}", text)
        readable = readable.replace("{predicate}", predicate.lower().replace("_", " "))
    return {
        "built": parsed["status"] == "parsed",
        "controlled_sentence": controlled,
        "canonical_sentence": (corpus_cnl.serialize(parsed["statement"])
                               if parsed["status"] == "parsed" else None),
        "record": parsed["record"],
        "parse_status": parsed["status"],
        "parse_errors": parsed["errors"],
        "sentence": readable,
        "roles": roles, "predicate": predicate, "modality": modality, "negated": negated,
        "contexts": [{"key": key, "text": text} for key, text in contexts],
        "decisions": {"predicate": predicate_reason, "modality": modality_reason},
        "abstention": None if parsed["status"] == "parsed" else "invalid_output",
        "reason": None if parsed["status"] == "parsed"
        else f"the rule built text the grammar refused: {parsed['errors'][0]['message']}"
        if parsed["errors"] else "the rule built text the grammar refused",
    }


# --- running a library over a passage -------------------------------------------------------------------------

def apply_rules(rules: Sequence[dict[str, Any]], analysis: dict[str, Any], *,
                groundings: dict[str, dict[str, Any]] | None = None,
                passage_id: str | None = None) -> dict[str, Any]:
    """Every rule against every sentence of a parsed passage.

    Returns candidates, abstentions and conflicts separately. A sentence two
    rules disagree about produces no candidate and one conflict: resolving it
    would mean choosing, and nothing here is entitled to choose.
    """
    candidates: list[dict[str, Any]] = []
    abstentions: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    attempts = 0
    for sentence in analysis.get("sentences") or []:
        built: list[dict[str, Any]] = []
        for rule in rules:
            attempts += 1
            found = match(rule, analysis, sentence, groundings=groundings)
            if not found["matched"]:
                abstentions.append({"rule_id": rule["rule_id"],
                                    "sentence_id": sentence.get("sentence_id"),
                                    "abstention": "excluded" if found.get("excluded")
                                    else ("conflict" if found.get("ambiguous")
                                          else "constraint_unmet"),
                                    "reasons": found["reasons"]})
                continue
            output = build(rule, analysis, sentence, found)
            if not output["built"]:
                abstentions.append({"rule_id": rule["rule_id"],
                                    "sentence_id": sentence.get("sentence_id"),
                                    "abstention": output.get("abstention")
                                    or "invalid_output",
                                    "reasons": [output.get("reason")]})
                continue
            built.append({**output, "rule_id": rule["rule_id"],
                          "rule_version": rule["version"],
                          "rule_status": rule["status"],
                          "pattern_families": rule.get("pattern_families") or [],
                          "sentence_id": sentence.get("sentence_id"),
                          "passage_id": passage_id,
                          "source_start": sentence.get("start"),
                          "source_end": sentence.get("end"),
                          "source_text": sentence.get("text"),
                          "pathway": "rule",
                          "match": found})
        if not built:
            continue
        agreed, disagreed = _resolve(built)
        candidates += agreed
        conflicts += disagreed
    return {"format": EXTRACTION_FORMAT, "rules_version": RULES_VERSION,
            "passage_id": passage_id, "candidates": candidates,
            "abstentions": abstentions, "conflicts": conflicts, "attempts": attempts,
            "rules": [{"rule_id": rule["rule_id"], "version": rule["version"],
                       "status": rule["status"]} for rule in rules]}


def _claim(candidate: dict[str, Any]) -> tuple[Any, ...]:
    """What two candidates have to agree on to be the same finding."""
    record = candidate.get("record") or {}
    return (candidate["sentence_id"],
            (record.get("predicate") or {}).get("name"),
            record.get("negated"),
            _fold(((record.get("source") or {}).get("text"))),
            _fold(((record.get("target") or {}).get("text"))))


def _fold(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _resolve(built: Sequence[dict[str, Any]]) -> tuple[list[dict[str, Any]],
                                                       list[dict[str, Any]]]:
    """Duplicates collapse; disagreements abstain.

    Two rules that produce the same claim are one finding with both rules
    recorded. Two rules that produce different claims about the same sentence
    are a conflict, and neither is kept: a subsystem that picked one would be
    guessing, and the point of this one is that it does not.
    """
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for candidate in built:
        groups.setdefault(_claim(candidate), []).append(candidate)
    if len(groups) > 1:
        return [], [{"sentence_id": built[0]["sentence_id"],
                     "abstention": "conflict",
                     "rules": sorted({candidate["rule_id"] for candidate in built}),
                     "claims": [{"rule_id": candidate["rule_id"],
                                 "controlled_sentence": candidate["controlled_sentence"]}
                                for candidate in built],
                     "reason": "two or more rules make different claims about this sentence; "
                               "none was chosen"}]
    agreed = []
    for candidates in groups.values():
        first = dict(candidates[0])
        first["rules"] = sorted({candidate["rule_id"] for candidate in candidates})
        first["duplicate_of"] = first["rules"][1:] if len(first["rules"]) > 1 else []
        agreed.append(first)
    return agreed, []


# --- the hybrid pipeline -------------------------------------------------------------------------------------

def extract(analysis: dict[str, Any], *, rules: Sequence[dict[str, Any]] = (),
            mode: str = "rule-first", llm: Callable[[], dict[str, Any]] | None = None,
            groundings: dict[str, dict[str, Any]] | None = None,
            passage_id: str | None = None,
            confirmed_empty: bool = False) -> dict[str, Any]:
    """One passage, one configurable pathway. Provenance on every finding.

    The four modes are the experiment's arms: `llm-only` is the baseline,
    `rule-only` measures what the library can do alone, `rule-first` is the
    hybrid that would run in production, and `parallel` runs both independently
    so they can be compared on the same passage without either influencing the
    other.

    `confirmed_empty` is the distinction the brief insists on: a passage with
    no matched rule is *not covered*, and a passage a person confirmed holds no
    finding is *empty*. They are never merged, because one is a gap in the rule
    library and the other is a labelled negative.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    report: dict[str, Any] = {
        "format": EXTRACTION_FORMAT, "rules_version": RULES_VERSION, "mode": mode,
        "passage_id": passage_id, "findings": [], "rule_result": None, "llm_result": None,
        "coverage": None, "abstentions": [], "conflicts": [],
        "llm_called": False, "llm_calls_avoided": 0,
        "confirmed_empty": bool(confirmed_empty),
    }
    rule_result = None
    if mode != "llm-only":
        rule_result = apply_rules(rules, analysis, groundings=groundings,
                                  passage_id=passage_id)
        report["rule_result"] = rule_result
        report["abstentions"] = rule_result["abstentions"]
        report["conflicts"] = rule_result["conflicts"]
    rule_findings = list((rule_result or {}).get("candidates") or [])
    if mode == "rule-only":
        report["findings"] = rule_findings
        report["llm_calls_avoided"] = 1 if rule_findings else 0
    elif mode == "llm-only":
        report["findings"], report["llm_result"] = _call_llm(llm)
        report["llm_called"] = True
    elif mode == "rule-first":
        covered = _covered_sentences(analysis, rule_findings)
        uncovered = [sentence for sentence in analysis.get("sentences") or []
                     if sentence.get("sentence_id") not in covered]
        report["findings"] = rule_findings
        if uncovered and llm is not None:
            # Partial extraction: a passage may hold several findings and the
            # library may cover some of them. The model is asked about what is
            # left, not about the whole passage again.
            extra, result = _call_llm(llm)
            report["llm_called"] = True
            report["llm_result"] = result
            report["findings"] = rule_findings + [
                {**finding, "pathway": "llm"} for finding in extra]
        elif not uncovered:
            report["llm_calls_avoided"] = 1
    else:  # parallel
        report["findings"] = rule_findings
        extra, result = _call_llm(llm)
        report["llm_called"] = llm is not None
        report["llm_result"] = result
        report["llm_findings"] = [{**finding, "pathway": "llm"} for finding in extra]
        report["agreement"] = _agreement(rule_findings, report["llm_findings"])
    # Coverage is measured against the rule pathway alone: a sentence the model
    # answered is a sentence the library did not cover, however the report reads.
    report["coverage"] = _coverage(analysis, rule_findings, mode=mode,
                                   confirmed_empty=confirmed_empty,
                                   conflicts=report["conflicts"],
                                   llm_findings=(report.get("llm_findings") or
                                                 [finding for finding in report["findings"]
                                                  if finding.get("pathway") == "llm"]))
    for finding in report["findings"]:
        finding.setdefault("pathway", "rule")
        finding["mode"] = mode
    return report


def _call_llm(llm: Callable[[], dict[str, Any]] | None) -> tuple[list[dict[str, Any]],
                                                                 dict[str, Any] | None]:
    """The fallback, called through a callable the caller supplies.

    This module never builds a model client. What it accepts is a function the
    caller already wired up, which is what keeps every other path in here
    model-free and testable.
    """
    if llm is None:
        return [], {"called": False,
                    "reason": "no model was supplied, so nothing was asked"}
    result = llm() or {}
    return list(result.get("findings") or []), {"called": True, **{
        key: value for key, value in result.items() if key != "findings"}}


def _covered_sentences(analysis: dict[str, Any],
                       findings: Sequence[dict[str, Any]]) -> set[str | None]:
    return {finding.get("sentence_id") for finding in findings}


def _coverage(analysis: dict[str, Any], rule_findings: Sequence[dict[str, Any]], *,
              mode: str, confirmed_empty: bool, conflicts: Sequence[dict[str, Any]],
              llm_findings: Sequence[dict[str, Any]] = ()) -> dict[str, Any]:
    """What happened to each sentence of the passage, in the terms that differ.

    `not_covered` means no rule matched. `confirmed_empty` means a person said
    there is nothing here. `conflicted` means rules disagreed.
    `extracted_by_llm` means the fallback answered where the library did not.
    Collapsing any of these into the others would make the coverage number
    meaningless - and `programmatic_coverage` in particular would stop measuring
    the thing the research question is about, which is how much the rules do
    without a model.

    Only this passage's own sentences are counted. A finding whose sentence id
    is not one of them covers nothing here, whatever produced it.
    """
    sentences = [sentence.get("sentence_id") for sentence in analysis.get("sentences") or []]
    within = set(sentences)
    by_rule = _covered_sentences(analysis, rule_findings) & within
    by_llm = (_covered_sentences(analysis, llm_findings) & within) - by_rule
    conflicted = {entry.get("sentence_id") for entry in conflicts}
    status = {}
    for sentence_id in sentences:
        if sentence_id in by_rule:
            status[sentence_id] = "extracted"
        elif sentence_id in conflicted:
            status[sentence_id] = "conflicted"
        elif sentence_id in by_llm:
            status[sentence_id] = "extracted_by_llm"
        elif confirmed_empty:
            status[sentence_id] = "confirmed_empty"
        else:
            status[sentence_id] = "not_covered"
    counts: dict[str, int] = {}
    for value in status.values():
        counts[value] = counts.get(value, 0) + 1
    return {"sentences": len(sentences), "by_status": counts, "status": status,
            "rule_extracted": sorted(by_rule), "llm_extracted": sorted(by_llm),
            "programmatic_coverage": round(len(by_rule) / len(sentences), 3)
            if sentences else None,
            "abstention_rate": round(
                (len(sentences) - len(by_rule)) / len(sentences), 3) if sentences else None,
            "note": "not_covered means no rule matched; confirmed_empty means a person said "
                    "there is no finding here; extracted_by_llm means the fallback answered. "
                    "These are different facts and are never merged. abstention_rate is the "
                    "share of sentences the rule library produced nothing for, which on a "
                    "confirmed_empty passage is the correct outcome rather than a failure."}


def _agreement(rule_findings: Sequence[dict[str, Any]],
               llm_findings: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """How far the two pathways agreed, for the parallel arm."""
    rules = {_claim(finding) for finding in rule_findings}
    models = {_claim(finding) for finding in llm_findings if finding.get("record")}
    return {"rule_findings": len(rule_findings), "llm_findings": len(llm_findings),
            "identical_claims": len(rules & models),
            "rule_only": len(rules - models), "llm_only": len(models - rules),
            "comparable": bool(models),
            "note": "claims are compared on predicate, negation and the two role fillers; a "
                    "model finding with no controlled record cannot be compared"}
