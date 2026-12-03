"""Proposing extraction rules from the corpus, by template induction.

This is the deliberately simple end of rule induction: take findings whose
semantic alignment a person validated, read the dependency arcs that actually
carried each role, generalise the lexical constraints over the group, and write
a rule document. No program synthesis, no search, no model.

What makes it worth having anyway is that the output is a rule a person can
read and argue with, and that every proposal records exactly which findings it
came from. What it proposes is `proposed`: nothing here promotes a rule, and
`corpus_rules.set_status` is the only way a rule's status moves.

The extension points, which the brief asks for and this module is shaped
around:

- `candidates()` decides which findings may inform a rule at all. Replacing its
  filter is how you induce from a different notion of validated.
- `generalise()` turns a group of findings into one rule's constraints. A
  smarter inducer - antiunification over dependency subtrees, a version-space
  search, a synthesiser over the controlled language - replaces this function
  and nothing else.
- `induce()` groups by a discovery family and calls the two above. Grouping by
  something other than a family means passing different groups.

An LLM may also *propose* a rule document: `from_proposal()` accepts one,
validates it against the schema, records `author: "llm"` with the model's name,
and leaves it `proposed`. Execution, testing and evaluation never call a model.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Sequence

from apps.interstitial.engine import corpus_align, corpus_cnl, corpus_parse
from apps.interstitial.engine.research import corpus_rules

INDUCTION_VERSION = "corpus-rule-induction/1"

# Roles a first rule is allowed to assign. The brief says to begin with a
# limited set of common patterns, and these are the two every extraction needs
# plus the predicate that joins them.
CORE_ROLES = ("source_entity", "target_entity")
# Arcs worth constraining on. Anything else in a parse is either not an
# argument or not reliable enough to put in a rule.
CORE_DEPS = ("nsubj", "nsubjpass", "nsubj:pass", "dobj", "obj", "agent", "obl:agent")
# Arcs that may end a two-step path: the object of a preposition hanging off the
# root is how ecological prose says "increased the cover of X".
NESTED_DEPS = ("pobj", "obj", "attr", "acomp", "oprd")
# How many arcs a path may have. Two covers the common cases; deeper paths are
# refused rather than approximated, because a rule nobody can read is not a
# rule this subsystem wants.
MAX_PATH = 2
# A lexical constraint is only written when the group is small enough that
# listing its lemmas means something; above this it is left open and the
# dependency structure carries the rule.
LEMMA_CEILING = 8


def candidates(findings: Sequence[Any], *, require_validated: bool = True) -> list[Any]:
    """The findings a rule may be induced from.

    By default only those whose alignment a person accepted: a rule induced
    from an unreviewed alignment is a rule induced from a model's guess. Pass
    `require_validated=False` to induce from everything, which is useful for
    exploring and is recorded on every rule it produces.
    """
    out = []
    for finding in findings:
        if not finding.alignments or finding.parse is None:
            continue
        if require_validated and not _validated(finding):
            continue
        out.append(finding)
    return out


def _validated(finding: Any) -> bool:
    reviewed = [record.get("reviewed") for record in finding.alignments]
    return any((entry or {}).get("decision") == "accepted" for entry in reviewed)


def _sentence_analysis(finding: Any) -> tuple[dict[str, Any], dict[str, Any]] | None:
    parse = finding.parse
    sentences = (parse or {}).get("sentences") or []
    if not parse or not sentences:
        return None
    return parse, sentences[0]


def role_arcs(finding: Any) -> dict[str, dict[str, Any]]:
    """Which dependency arc carried each semantic role, for one finding.

    The join the whole subsystem rests on: the alignment says which characters
    of the sentence are the source, the parse says which token heads those
    characters, and the arc from the root to that token is what a rule can be
    written against.
    """
    found = _sentence_analysis(finding)
    if found is None:
        return {}
    analysis, sentence = found
    root = (sentence.get("root") or {}).get("i")
    out: dict[str, dict[str, Any]] = {}
    for record in finding.alignments:
        role = record.get("role")
        if role not in CORE_ROLES:
            continue
        spans = [span for span in record.get("sentence_spans") or []
                 if span.get("start") is not None]
        if not spans:
            continue
        tokens = corpus_parse.tokens_in(analysis, spans[0]["start"], spans[0]["end"])
        heads = corpus_parse.heads_of(analysis, tokens)
        if not heads:
            continue
        head = heads[0]
        path = _path_from_root(analysis, head, root)
        if path is None:
            continue
        out[role] = {"path": path, "pos": head["pos"], "lemma": head["lemma"],
                     "dep": head["dep"], "i": head["i"], "steps": len(path)}
    return out


def _path_from_root(analysis, head, root):
    """The dependency path from the sentence's root down to a role's head token.

    A rule can only match an arc it can walk, so an inducer that wrote
    `{from: root, dep: pobj}` would write a rule that never fires: a `pobj`
    hangs off a preposition, not off the root. One or two steps are written
    (`root -> prep -> pobj` is the common ecological case, "increased the cover
    of X"); anything deeper is refused rather than approximated.
    """
    if root is None:
        return None
    by_index = {token["i"]: token for token in analysis["tokens"]}
    steps = []
    current = head
    for _ in range(MAX_PATH):
        steps.insert(0, {"dep": current["dep"], "pos": current["pos"]})
        if current["head"] == root:
            return steps
        parent = by_index.get(current["head"])
        if parent is None or parent["i"] == current["i"]:
            return None
        current = parent
    return None


def _writable(signature: str) -> bool:
    """Whether a dependency path is one this inducer will bind a role to."""
    deps = signature.split(">")
    return deps[-1] in CORE_DEPS or deps[-1] in NESTED_DEPS


def generalise(group: Sequence[Any], *, lemma_ceiling: int = LEMMA_CEILING) -> dict[str, Any]:
    """One group of findings into one rule's constraints, and what they cost.

    Deliberately conservative. A constraint is written only where the whole
    group agrees on it: a voice every member shares, an arc every member's role
    sits on, and a root lemma set small enough to be meaningful. Where the group
    disagrees, the constraint is left out and `generalisations` says so, because
    a rule that silently drops a distinction is the failure mode this subsystem
    is supposed to avoid.
    """
    report: dict[str, Any] = {"members": len(group), "generalisations": [], "refusals": []}
    voices = {(_sentence_analysis(finding) or (None, {}))[1].get("voice") for finding in group}
    voice = voices.pop() if len(voices) == 1 else None
    if voice is None:
        report["refusals"].append("the group mixes voices, so no voice constraint was written")
    roots = [(_sentence_analysis(finding) or (None, {}))[1].get("root") or {}
             for finding in group]
    root_pos = {root.get("pos") for root in roots if root.get("pos")}
    root_lemmas = sorted({(root.get("lemma") or "").lower() for root in roots
                          if root.get("lemma")})
    paths_by_role: dict[str, Counter] = {}
    pos_by_role: dict[str, Counter] = {}
    for finding in group:
        for role, arc in role_arcs(finding).items():
            signature = ">".join(step["dep"] for step in arc["path"])
            paths_by_role.setdefault(role, Counter())[signature] += 1
            pos_by_role.setdefault(role, Counter())[arc["pos"]] += 1
    dependency: list[dict[str, Any]] = []
    assign: dict[str, Any] = {}
    chosen: dict[str, str] = {}
    for role in CORE_ROLES:
        counts = paths_by_role.get(role)
        if not counts:
            report["refusals"].append(f"no member's {role} sat on a dependency path from the "
                                      "root, so the rule cannot bind it")
            continue
        # Among the paths this inducer can write a rule against, not among all
        # of them: a group that mostly sat on `nsubj` has a rule in it even if
        # its commonest path is `nsubj>amod`, which no rule can bind.
        usable = Counter({signature: count for signature, count in counts.items()
                          if _writable(signature)})
        if not usable:
            report["refusals"].append(
                f"{role} sat on {', '.join(sorted(counts))}, none of which is an argument "
                "path this inducer writes rules against")
            continue
        signature = usable.most_common(1)[0][0]
        members = sum(counts.values())
        if len(counts) > 1:
            report["refusals"].append(
                f"{role} sat on {len(counts)} different paths "
                f"({', '.join(sorted(counts))}); the rule takes {signature}, which "
                f"{usable[signature]} of {members} member(s) sat on, and is narrower "
                "than the group")
        deps = signature.split(">")
        bind = "source" if role == "source_entity" else "target"
        for step, dep in enumerate(deps):
            last = step == len(deps) - 1
            arc = {"from": "root" if step == 0 else f"{bind}_via{step}", "dep": dep}
            if last:
                arc["pos"] = sorted(pos_by_role[role])
                arc["bind"] = bind
            else:
                arc["bind"] = f"{bind}_via{step + 1}"
            dependency.append(arc)
        assign[role] = {"from": bind, "span": "subtree"}
        chosen[role] = signature
        report["generalisations"].append(
            f"{role} <- {' then '.join(deps)} from the root, "
            f"{'/'.join(sorted(pos_by_role[role]))}")
    if len(chosen) > 1 and len(set(chosen.values())) == 1:
        # Both roles resolved to one path, so the rule would assign one token to
        # both of them. That is not a rule, it is a coincidence of the group.
        report["refusals"].append(
            "every core role resolved to the same path (" + next(iter(chosen.values()))
            + "), so no rule was written: one token cannot be both the source and the target")
        assign = {}
        dependency = []
    predicates = Counter(finding.predicate["name"] for finding in group
                         if finding.predicate)
    predicate: dict[str, Any] = {}
    if predicates:
        if len(predicates) == 1 and root_lemmas and len(root_lemmas) <= lemma_ceiling:
            name = predicates.most_common(1)[0][0]
            predicate = {"from": "root", "by": {"lemma": {lemma: name
                                                          for lemma in root_lemmas}}}
            report["generalisations"].append(
                f"predicate <- the root lemma, one of {', '.join(root_lemmas)} -> {name}")
        elif len(predicates) == 1:
            predicate = {"normalize": predicates.most_common(1)[0][0]}
            report["generalisations"].append(
                f"predicate <- fixed at {predicates.most_common(1)[0][0]}; the group's root "
                f"lemmas ({len(root_lemmas)}) were too many to list")
        else:
            report["refusals"].append(
                "the group's members normalize to " + ", ".join(sorted(predicates))
                + "; a rule cannot choose between them, so none was written and the "
                  "proposal is incomplete")
    else:
        report["refusals"].append("no member has a controlled sentence, so there is no "
                                  "predicate to normalize to")
    flags: dict[str, Any] = {}
    for flag in ("negation", "modal", "conditional", "comparative"):
        values = {bool((_sentence_analysis(finding) or (None, {}))[1].get(
            {"negation": "negation", "modal": "modals", "conditional": "conditionals",
             "comparative": "comparatives"}[flag])) for finding in group}
        if len(values) == 1:
            flags[flag] = values.pop()
    operations = Counter(operation for finding in group
                         for _, ops in finding.operations for operation in ops)
    inferring = set(operations) & set(corpus_align.INFERRING)
    if inferring:
        report["refusals"].append(
            "the group's alignments declare " + ", ".join(sorted(inferring))
            + ", which no deterministic rule can reproduce; the proposal is marked and "
              "should not be promoted on this evidence")
    match: dict[str, Any] = {"dependency": dependency, "require": flags}
    if voice:
        match["voice"] = voice
    if root_pos:
        match["root"] = {"pos": sorted(root_pos)}
        if root_lemmas and len(root_lemmas) <= lemma_ceiling:
            match["root"]["lemma"] = root_lemmas
            report["generalisations"].append(
                f"the root's lemma is constrained to {', '.join(root_lemmas)}")
        else:
            report["refusals"].append(
                f"the group's {len(root_lemmas)} root lemmas were too many to constrain, so "
                "the rule matches on structure alone and is wider than the group")
    # An association in the source must not be matched by a causal rule.
    if predicate and _is_causal(predicate):
        match["exclude"] = [{"lemma_anywhere": ["associate", "associated", "correlate",
                                                "correlated"]}]
        report["generalisations"].append(
            "association wording is excluded, so a causal rule cannot fire on a correlation")
    return {"match": match, "assign": assign, "predicate": predicate, "report": report,
            "operations": dict(operations), "inferring": sorted(inferring)}


def _is_causal(predicate: dict[str, Any]) -> bool:
    names = ([predicate["normalize"]] if predicate.get("normalize") else
             [name for table in (predicate.get("by") or {}).values()
              for name in table.values()])
    return any(corpus_cnl.REGISTRY[name].causal for name in names
               if name in corpus_cnl.REGISTRY)


def induce(findings: Sequence[Any], *, view: str = "dependency", minimum: int = 2,
           require_validated: bool = True, lemma_ceiling: int = LEMMA_CEILING,
           prefix: str = "rule") -> list[dict[str, Any]]:
    """The proposals of an induction run. `induce_run` also returns its refusals."""
    return induce_run(findings, view=view, minimum=minimum,
                      require_validated=require_validated,
                      lemma_ceiling=lemma_ceiling, prefix=prefix)["proposals"]


def induce_run(findings: Sequence[Any], *, view: str = "dependency", minimum: int = 2,
               require_validated: bool = True, lemma_ceiling: int = LEMMA_CEILING,
               prefix: str = "rule") -> dict[str, Any]:
    """Propose one rule per pattern family, from the findings that may inform it.

    Returns the rule documents in `proposed` status - each recording the family
    it came from, every finding it was induced from, and what the generalisation
    refused to do - together with the families no rule was written for and why.
    A run that proposes nothing is the run whose refusals matter most, so they
    are returned here rather than carried on a proposal that may not exist.

    Nothing is promoted and nothing is added to a library: that is the caller's
    decision, deliberately.
    """
    from apps.interstitial.engine.research import corpus_discover as discover
    usable = candidates(findings, require_validated=require_validated)
    groups: dict[str, list[Any]] = {}
    for finding in usable:
        key = discover.VIEWS[view].key(finding)
        if key:
            groups.setdefault(key, []).append(finding)
    proposals: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for number, (key, group) in enumerate(
            sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])), 1):
        if len(group) < minimum:
            continue
        found = generalise(group, lemma_ceiling=lemma_ceiling)
        # A rule that cannot bind both core roles can never build an output, so
        # proposing it would only produce abstentions. The refusal is already
        # recorded in the generalisation report.
        if set(CORE_ROLES) - set(found["assign"]) or not found["predicate"]:
            skipped.append({"family_key": key, "members": len(group),
                            "reasons": found["report"]["refusals"]})
            continue
        family_id = f"fam:{view}:{discover.digest([view, key])[:12]}"
        display = discover.VIEWS[view].display
        rule = corpus_rules.new_rule(
            f"{prefix}:{view}:{number:04d}",
            f"induced from {len(group)} finding(s) of {key}",
            match=found["match"], assign=found["assign"], predicate=found["predicate"],
            output={"controlled_sentence": "built from the assigned roles",
                    "sentence": "{source_entity} {predicate} {target_entity}."},
            pattern_families=[family_id],
            author="induced", author_name=INDUCTION_VERSION,
            generation_method=f"template induction over the {view} view, "
                              f"{'validated' if require_validated else 'all'} alignments",
            source_examples=[finding.sentence_id for finding in group],
            positive_examples=[finding.sentence_id for finding in group],
            notes=(display(group[0]) if display else key))
        rule["induction"] = {
            "format": INDUCTION_VERSION, "view": view, "family_key": key,
            "family_id": family_id, "members": len(group),
            "require_validated": require_validated,
            "lemma_ceiling": lemma_ceiling,
            "generalisations": found["report"]["generalisations"],
            "refusals": found["report"]["refusals"],
            "operations": found["operations"],
            "declares_inference": found["inferring"],
            "documents": sorted({finding.doc_id for finding in group}),
            "caveat": "a proposal, induced from this corpus; it has not been evaluated and "
                      "must not be promoted without an evaluation on held-out documents",
        }
        problems = corpus_rules.validate_rule(rule)
        if problems:
            rule["induction"]["schema_problems"] = problems
        proposals.append(rule)
    if skipped and proposals:
        # Also carried on the first proposal, so a saved proposal file says what
        # the same run could not do.
        proposals[0]["induction"]["families_skipped"] = skipped
    return {"format": INDUCTION_VERSION, "view": view, "minimum": minimum,
            "require_validated": require_validated, "lemma_ceiling": lemma_ceiling,
            "findings": len(findings), "usable": len(usable),
            "families": len(groups),
            "families_at_minimum": sum(1 for group in groups.values()
                                       if len(group) >= minimum),
            "proposals": proposals, "families_skipped": skipped,
            "summary": summarize(proposals)}


def from_proposal(document: dict[str, Any], *, model: str,
                  rule_id: str | None = None) -> dict[str, Any]:
    """Accept a rule a model proposed, as a proposal and nothing more.

    The document is validated against the schema before it is returned, so a
    model cannot introduce a rule the executor would not understand; and the
    provenance says a model wrote it, so no evaluation can later be mistaken for
    a human's work.
    """
    rule = corpus_rules.new_rule(
        rule_id or document.get("rule_id") or "rule:llm:0001",
        document.get("name") or "proposed by a model",
        match=document.get("match") or {}, assign=document.get("assign") or {},
        output=document.get("output") or {"controlled_sentence": "built from the roles"},
        predicate=document.get("predicate"), modality=document.get("modality"),
        pattern_families=document.get("pattern_families") or (),
        author="llm", author_name=model,
        generation_method="proposed by a language model, validated against the rule schema",
        source_examples=document.get("source_examples") or (),
        notes=document.get("notes"))
    problems = corpus_rules.validate_rule(rule)
    rule["induction"] = {"format": INDUCTION_VERSION, "proposed_by": model,
                         "schema_problems": problems,
                         "caveat": "a model's proposal. It is executed only after it "
                                   "validates, and promoted only by an explicit decision "
                                   "on evaluation evidence."}
    return rule


def summarize(proposals: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """What an induction run produced, in the terms a reviewer needs."""
    return {
        "format": INDUCTION_VERSION,
        "proposals": len(proposals),
        "by_view": dict(Counter((rule.get("induction") or {}).get("view")
                                for rule in proposals)),
        "with_refusals": sum(1 for rule in proposals
                             if (rule.get("induction") or {}).get("refusals")),
        "declaring_inference": sum(1 for rule in proposals
                                   if (rule.get("induction") or {}).get("declares_inference")),
        "with_schema_problems": sum(1 for rule in proposals
                                    if (rule.get("induction") or {}).get("schema_problems")),
        "statuses": dict(Counter(rule["status"] for rule in proposals)),
        "findings_used": sorted({sentence_id for rule in proposals
                                 for sentence_id in rule["provenance"]["source_examples"]}),
        "caveat": "every proposal is `proposed`. None has been evaluated, and promotion is "
                  "an explicit decision made on an evaluation against held-out documents.",
    }
