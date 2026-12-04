"""Writing the first controlled sentence: the one model call in this layer.

`corpus_cnl.py` is deliberately free of any model client - a test asserts it -
because everything it does has to be deterministic. Getting a *first* draft of
a controlled sentence out of an interstitial sentence is the one part that is
not, so it lives here, on its own, and is replaceable: a reviewer may write a
controlled sentence by hand, a later rule-based generator may write it, and
nothing downstream changes, because what everything downstream reads is the
parse.

What the model returns is a candidate. The grammar decides whether it is a
controlled sentence: `corpus_cnl.envelope` parses every candidate on the way in
and records `invalid` with the position where it failed, which is the signal
this layer exists to produce. A failed candidate is kept, not repaired by
another call.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import yaml

from apps.interstitial.engine import corpus
from apps.interstitial.engine import corpus_cnl as cnl
from apps.interstitial.engine import model_support as support

GENERATE_VERSION = "corpus-cnl-generate/1"
DEFAULT_PROMPTS = Path(__file__).resolve().parent / "corpus_cnl_prompts.md"
CHUNK = 8


def load_prompts(path: Path | str = DEFAULT_PROMPTS):
    from apps.interstitial.engine import warp_prompts
    return warp_prompts.load(path)


def predicates_block() -> str:
    return "\n".join(
        f"- {name}: {entry.description}" for name, entry in cnl.REGISTRY.items())


def modalities_block() -> str:
    return "\n".join(f"- {name}: {entry['use']}" for name, entry in cnl.MODALITIES.items())


def context_keys_block() -> str:
    lines = []
    for key, entry in cnl.CONTEXT_KEYS.items():
        values = entry.get("values")
        lines.append(f"- {key}: {entry['use']}"
                     + (f" (one of: {', '.join(values)})" if values else ""))
    return "\n".join(lines)


def items_for(state: dict[str, Any], findings: Sequence[dict[str, Any]]) -> str:
    """The findings to write controlled sentences for, with any terms to reuse.

    A validated ontology identifier the annotation already selected is handed
    over so the model can reuse it rather than inventing one; the prompt forbids
    writing an identifier that is not in the item.
    """
    items = []
    for finding in findings:
        terms = _terms_for(finding)
        items.append({"finding_id": finding["finding_id"],
                      "interstitial_sentence": finding.get("sentence"),
                      "kind": finding.get("kind"),
                      "attribution": finding.get("attribution"),
                      "cited_source": finding.get("cited_source"),
                      "ontology_identifiers": terms or None})
    return yaml.safe_dump(items, allow_unicode=True, sort_keys=False, width=100)


def _terms_for(finding: dict[str, Any]) -> list[dict[str, str]]:
    envelope = finding.get("annotation")
    if not isinstance(envelope, dict):
        return []
    grounding = envelope.get("grounding")
    if grounding is None:
        grounding = (envelope.get("result") or {}).get("grounding") or {}
    return [{"id": term["id"], "label": term["label"]}
            for term in grounding.get("selected_terms") or []
            if term.get("id") and term.get("label")]


def generate_chunk(caller: Any, state: dict[str, Any], findings: Sequence[dict[str, Any]], *,
                   prompts: Any = None,
                   label: str = "") -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """One model call over a handful of findings. Returns candidates by finding id."""
    prompts = prompts or load_prompts()
    stage = prompts.stage("cnl")
    variables = {"predicates": predicates_block(), "modalities": modalities_block(),
                 "context_keys": context_keys_block(), "items": items_for(state, findings)}
    system = support.with_output_schema(
        support.fill(stage.system, {key: variables[key]
                                    for key in ("predicates", "modalities", "context_keys")},
                     where="controlled language"), stage.schema)
    user = support.fill(stage.user, {"items": variables["items"]},
                        where="controlled language")
    prompt = corpus.prompt_record(stage.stage_version, stage.version, stage.name, system,
                                  stage.user, variables, rendered_user=user)
    payload, info = caller.call("cnl", system, user, stage.schema, label)
    candidates = {str(item.get("finding_id")): item
                  for item in payload.get("sentences") or []}
    return candidates, {"prompt": prompt, "call": info, "raw": payload}


def run(caller: Any, state: dict[str, Any], *, findings: Iterable[str] | None = None,
        refresh: bool = False, chunk: int = CHUNK, model: dict[str, Any] | None = None,
        prompts: Any = None,
        progress: Callable[[str], None] = lambda _: None) -> dict[str, Any]:
    """Write a controlled sentence for each finding that needs one, in place.

    The parse happens here, on the way in, so the report says how many of the
    model's candidates the grammar actually accepted - which is the number
    worth watching as the prompt is tuned.
    """
    chosen = set(findings) if findings is not None else None
    todo = [finding for finding in state.get("findings") or []
            if (chosen is None or finding["finding_id"] in chosen)
            and (refresh or cnl.needs_cnl(finding))
            and finding.get("review") != "ignored"
            and (finding.get("sentence") or "").strip()]
    report: dict[str, Any] = {"version": GENERATE_VERSION, "grammar_version": cnl.GRAMMAR_VERSION,
              "registry_version": cnl.REGISTRY_VERSION, "findings": len(todo),
              "written": 0, "parsed": 0, "invalid": 0, "refused": 0, "failed": 0,
              "by_status": {}, "error": None}
    if not cnl.available():
        report["error"] = ("Lark is not installed, so a controlled sentence could not be "
                           "parsed; install it with `pip install lark`")
        return report
    if not todo:
        return report
    batches = [todo[at:at + max(1, chunk)] for at in range(0, len(todo), max(1, chunk))]
    for number, batch in enumerate(batches, 1):
        progress(f"Writing controlled sentences {number} of {len(batches)} "
                 f"({', '.join(finding['finding_id'] for finding in batch)}).")
        try:
            candidates, info = generate_chunk(caller, state, batch, prompts=prompts,
                                              label=f"{state.get('id', '')}-cnl{number}")
        except Exception as exc:
            for finding in batch:
                finding["cnl"] = {**cnl.envelope("", sentence=finding.get("sentence"),
                                                 model=model,
                                                 previous=finding.get("cnl")
                                                 if isinstance(finding.get("cnl"), dict)
                                                 else None),
                                  "error": str(exc)}
                report["failed"] += 1
            continue
        for finding in batch:
            candidate = candidates.get(finding["finding_id"]) or {}
            text = (candidate.get("controlled_sentence") or "").strip()
            previous = finding.get("cnl") if isinstance(finding.get("cnl"), dict) else None
            envelope = cnl.envelope(text, generated_by="llm", model=model,
                                    prompt=info["prompt"], sentence=finding.get("sentence"),
                                    previous=previous)
            envelope["call"] = info["call"]
            envelope["note"] = candidate.get("note") or None
            envelope["refusal"] = candidate.get("refusal") or None
            finding["cnl"] = envelope
            report["written"] += 1
            status = envelope["status"]
            report["by_status"][status] = report["by_status"].get(status, 0) + 1
            if status == "parsed":
                report["parsed"] += 1
            elif envelope["refusal"]:
                report["refused"] += 1
            else:
                report["invalid"] += 1
    return report
