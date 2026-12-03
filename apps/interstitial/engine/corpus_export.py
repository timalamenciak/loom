"""JSONL export of the parallel corpus, with a manifest that stands on its own.

The export is a dataset, not a download of the application's state. It is meant
to be opened by something that has never heard of this tool: one JSON object per
line, offsets into a canonical text the export carries, identifiers that are the
same wherever the corpus is read, and a manifest that says which schema and
pipeline versions produced it and what is in it.

Two shapes, one builder:

- **a directory** (`write`): `manifest.json`, `README.md` and one `.jsonl` per
  record type. This is the research artefact - streamable, greppable, and
  loadable a file at a time.
- **one stream** (`stream`): the same records as a single `.jsonl` whose first
  line is the manifest and where every line carries `record_type`. This is what
  the browser downloads, because a browser downloads one file.

Record types, and what each is for:

| file | one line is | the point |
|---|---|---|
| `documents.jsonl` | one paper: ids, DOI, content hashes, the text extraction version, the canonical text itself | the prose side, and the text every offset means |
| `passages.jsonl` | one source passage: offsets, the article's own characters, the quotation it was located from | shared between every sentence that cites it |
| `interstitial_sentences.jsonl` | one normalized sentence with its source passages, their surrounding context, its review state and its whole revision history | the parallel corpus record |
| `annotations.jsonl` | one structured knowledge representation (WARP fragment or CAMO record) and what validated it | the target of the extraction task |
| `alignments.jsonl` | one semantic role of one sentence: which source characters became which sentence characters, and what was done to them | the transformation itself, which is what a symbolic rule is induced from |
| `parses.jsonl` | one analysed text - an interstitial sentence, or a cited source passage - with every token's lemma, tag, dependency and morphology, and the sentence's tree, voice, arguments and more | the grammar, derived by a parser and never asserted |
| `patterns.jsonl` | one representation of one sentence at one of six levels of abstraction, with its pattern id | shared ids are recurring structure: the candidates for an executable rule |
| `controlled_sentences.jsonl` | one finding's controlled sentence, its canonical spelling and its typed semantic record, beside the prose and the sentence | the intermediate representation a deterministic converter reads |
| `extraction_runs.jsonl` | one run: model, exact prompt, generation parameters, timestamps, pipeline and schema versions | what produced the sentences, reproducibly |
| `coverage.jsonl` | one paragraph of one paper and what became of it | the negatives, which a trained extractor needs as much as the positives |

Nothing is invented for a paper that predates the corpus: those records carry
`gaps` naming each piece of provenance that was never recorded, `provenance_complete`
is false, and the manifest counts them so a consumer can filter on it.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Iterator

from apps.interstitial.engine import (
    corpus,
    corpus_align,
    corpus_cnl,
    corpus_parse,
    corpus_patterns,
    corpus_text,
    review_state,
)

EXPORT_FORMAT = "interstitial-corpus-export/1"
MANIFEST_FORMAT = "interstitial-corpus-manifest/1"
STREAM_SUFFIX = ".corpus.jsonl"

# Record type -> the file it is written to. The order is the order the stream
# emits them in, which is also the order they are easiest to read in: the text
# first, then what was drawn from it.
FILES = (("documents", "documents.jsonl"),
         ("extraction_runs", "extraction_runs.jsonl"),
         ("passages", "passages.jsonl"),
         ("interstitial_sentences", "interstitial_sentences.jsonl"),
         ("annotations", "annotations.jsonl"),
         ("alignments", "alignments.jsonl"),
         ("parses", "parses.jsonl"),
         ("patterns", "patterns.jsonl"),
         ("controlled_sentences", "controlled_sentences.jsonl"),
         ("coverage", "coverage.jsonl"))


def line(record: dict[str, Any]) -> str:
    """One JSONL line: compact, UTF-8 as itself, keys in the order they were built."""
    return json.dumps(record, ensure_ascii=False, sort_keys=False) + "\n"


def collect(papers: Iterable[tuple[dict[str, Any], Path]], *, with_drafts: bool = False,
            window: int = 600, include_text: bool = True) -> dict[str, Any]:
    """Every paper's corpus records, gathered and deduplicated across papers.

    Papers are read, never written: a state handed in here is not saved, so
    exporting cannot change an annotation. A document that appears twice (the
    same PDF uploaded twice, or a paper migrated into a second directory) is one
    document in the corpus, and its passages are merged by passage id, which is
    exactly what the content-derived identifiers are for.
    """
    collected: dict[str, list[dict[str, Any]]] = {name: [] for name, _ in FILES}
    seen_documents: dict[str, dict[str, Any]] = {}
    seen_passages: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for state, directory in papers:
        found = corpus.records(state, Path(directory), with_drafts=with_drafts, window=window,
                               include_text=include_text)
        errors += found.get("errors") or []
        for document in found["documents"]:
            # Keyed on the text, not the paper: the same PDF converted two ways
            # is two canonical texts and two sets of offsets, and only an
            # identical text can be merged.
            key = document.get("text_id") or document["doc_id"]
            previous = seen_documents.get(key)
            if previous is None:
                seen_documents[key] = document
                collected["documents"].append(document)
            else:
                previous.setdefault("also_known_as", []).append(document.get("paper_id"))
        for passage in found["passages"]:
            if passage["passage_id"] not in seen_passages:
                seen_passages[passage["passage_id"]] = passage
                collected["passages"].append(passage)
        collected["extraction_runs"] += found["runs"]
        collected["interstitial_sentences"] += found["sentences"]
        collected["annotations"] += found["annotations"]
        collected["alignments"] += found["alignments"]
        # The linguistic layer is read from its cache, not from the paper: a
        # parse is recomputable, so none of it is stored in `state.json`.
        collected["parses"] += corpus_parse.parse_records(state, Path(directory))
        collected["patterns"] += corpus_patterns.records_for(state, Path(directory))
        for finding, record in zip(state.get("findings") or [], found["sentences"]):
            collected["controlled_sentences"] += corpus_cnl.records_for(
                state, finding, sentence_id=record["sentence_id"])
        collected["coverage"] += found["coverage"]
    return {**collected, "errors": errors}


def statistics(collected: dict[str, Any]) -> dict[str, Any]:
    """What is in the dataset, in the terms a consumer would filter on."""
    sentences = collected["interstitial_sentences"]
    annotations = collected["annotations"]
    coverage = collected["coverage"]
    return {
        "documents": len({d.get("doc_id") for d in collected["documents"]}),
        "canonical_texts": len(collected["documents"]),
        "documents_with_doi": sum(1 for d in collected["documents"] if d.get("doi")),
        "characters_of_prose": sum((d.get("text") or {}).get("characters") or 0
                                   for d in collected["documents"]),
        "extraction_runs": len(collected["extraction_runs"]),
        "extraction_runs_reconstructed": sum(1 for r in collected["extraction_runs"]
                                             if r.get("reconstructed")),
        "passages": len(collected["passages"]),
        "passages_verbatim": sum(1 for p in collected["passages"]
                                 if (p.get("resolution") or {}).get("verbatim")),
        "interstitial_sentences": len(sentences),
        "sentences_edited_by_a_reviewer": sum(1 for s in sentences if s.get("edited")),
        "sentences_with_no_source_passage": sum(1 for s in sentences if not s.get("passage_ids")),
        "sentences_with_complete_provenance": sum(1 for s in sentences
                                                  if s.get("provenance_complete")),
        "by_sentence_review": dict(Counter(s.get("review_status") for s in sentences)),
        "by_sentence_kind": dict(Counter(s.get("kind") for s in sentences)),
        "by_attribution": dict(Counter(s.get("attribution") for s in sentences)),
        "by_annotation_status": dict(Counter(s.get("annotation_status") for s in sentences)),
        "revisions": sum(len(s.get("revisions") or []) for s in sentences),
        "by_revision_agent": dict(Counter(entry.get("agent") for s in sentences
                                          for entry in s.get("revisions") or [])),
        "annotations": len(annotations),
        "by_annotation_kind": dict(Counter(a.get("kind") for a in annotations)),
        "annotations_exportable": sum(1 for a in annotations if a.get("exportable")),
        "statements_linked": sum(len(a.get("statement_ids") or []) for a in annotations),
        "alignments": alignment_statistics(collected["alignments"], sentences),
        "linguistic": parse_statistics(collected["parses"]),
        "patterns": pattern_statistics(collected["patterns"]),
        "controlled_language": cnl_statistics(collected["controlled_sentences"]),
        "coverage": corpus.coverage_summary(coverage),
        "many_to_many": {
            "passages_cited_by_more_than_one_sentence": _shared_passages(sentences),
            "sentences_citing_more_than_one_passage": sum(
                1 for s in sentences if len(s.get("passage_ids") or []) > 1),
        },
    }


def alignment_statistics(alignments: list[dict[str, Any]],
                         sentences: list[dict[str, Any]]) -> dict[str, Any]:
    """What the alignment layer holds, in the terms an experiment filters on.

    `by_evidence_class` is the one to read first: `copied` and `explicated`
    alignments are supported by the article, `inferred` ones are the model
    going beyond it, and an experiment in deterministic extraction usually
    wants the first two and the count of the third.
    """
    aligned = {alignment["sentence_id"] for alignment in alignments}
    return {
        "alignments": len(alignments),
        "sentences_aligned": len(aligned),
        "sentences_not_aligned": sum(1 for s in sentences if s["sentence_id"] not in aligned),
        "by_role": dict(Counter(a.get("role") for a in alignments)),
        "by_status": dict(Counter(a.get("status") for a in alignments)),
        "by_evidence_class": dict(Counter(a.get("evidence_class") for a in alignments)),
        "by_operation": dict(Counter(name for a in alignments
                                     for name in a.get("operations") or [])),
        "implicit": sum(1 for a in alignments if a.get("implicit")),
        "prompts": sorted({a["prompt_id"] for a in alignments if a.get("prompt_id")}),
        "models": sorted({a["model"] for a in alignments if a.get("model")}),
        "source_spans": sum(len(a.get("source_spans") or []) for a in alignments),
        "cross_sentence": sum(1 for a in alignments
                              if len({span.get("passage_id")
                                      for span in a.get("source_spans") or []
                                      if span.get("passage_id")}) > 1),
        "reviewed": dict(Counter((a.get("reviewed") or {}).get("decision")
                                 for a in alignments if a.get("reviewed"))),
        "sentences_with_inference": len({a["sentence_id"] for a in alignments
                                         if a.get("evidence_class") == "inferred"}),
        "mean_sentence_coverage": round(
            sum((s.get("alignment") or {}).get("coverage") or 0 for s in sentences
                if s["sentence_id"] in aligned) / len(aligned), 3) if aligned else None,
    }


def cnl_statistics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """What the controlled language covers, and how much of it parses.

    `by_parse_status` is the number to read first: a controlled sentence that
    does not parse is a sentence a model wrote and the grammar refused, which
    is exactly the signal the layer exists to give.
    """
    parsed = [row for row in rows if row.get("parse_status") == "parsed"]
    return {
        "controlled_sentences": len(rows),
        "parsed": len(parsed),
        "by_parse_status": dict(Counter(row.get("parse_status") for row in rows)),
        "by_cnl_status": dict(Counter(row.get("cnl_status") for row in rows)),
        "by_predicate": dict(Counter((row.get("record") or {}).get("predicate", {}).get("name")
                                     for row in parsed)),
        "by_family": dict(Counter((row.get("record") or {}).get("predicate", {}).get("family")
                                  for row in parsed)),
        "by_modality": dict(Counter(((row.get("record") or {}).get("modality") or {})
                                    .get("token") for row in parsed)),
        "negated": sum(1 for row in parsed if (row.get("record") or {}).get("negated")),
        "hedged": sum(1 for row in parsed if (row.get("record") or {}).get("hedged")),
        "with_grounding": sum(1 for row in parsed
                              if ((row.get("record") or {}).get("source") or {})
                              .get("grounding", {}).get("identifier")),
        "context_keys": dict(Counter(
            context["key"] for row in parsed
            for context in (row.get("record") or {}).get("contexts") or [])),
        "already_canonical": sum(1 for row in parsed
                                 if row.get("controlled_sentence") == row.get(
                                     "canonical_sentence")),
        "reviewed": dict(Counter((row.get("reviewed") or {}).get("decision")
                                 for row in rows if row.get("reviewed"))),
        "grammar_versions": sorted({row.get("grammar_version") for row in rows
                                    if row.get("grammar_version")}),
        "registry_versions": sorted({row.get("registry_version") for row in rows
                                     if row.get("registry_version")}),
        "generated_by": dict(Counter(row.get("generated_by") for row in rows)),
        "derived_by": "grammar",
    }


def parse_statistics(parses: list[dict[str, Any]]) -> dict[str, Any]:
    """What the linguistic layer covered, and with what.

    `parsers` is the one to read first: an analysis is only comparable with
    another from the same parser and model version, and a corpus assembled
    across a model upgrade says so here rather than silently mixing the two.
    """
    units = Counter(parse.get("unit") for parse in parses)
    sentences = [sentence for parse in parses for sentence in parse.get("sentences") or []]
    return {
        "analyses": len(parses),
        "by_unit": dict(units),
        "tokens": sum(len(parse.get("tokens") or []) for parse in parses),
        "sentences": len(sentences),
        "parsers": sorted({json.dumps({key: (parse.get("provenance") or {}).get(key)
                                       for key in ("parser", "model", "model_version",
                                                   "library_version", "analysis_version",
                                                   "label_scheme")}, sort_keys=True)
                           for parse in parses}),
        "by_voice": dict(Counter(sentence.get("voice") for sentence in sentences)),
        "with_negation": sum(1 for s in sentences if s.get("negation")),
        "with_modal": sum(1 for s in sentences if s.get("modals")),
        "with_conditional": sum(1 for s in sentences if s.get("conditionals")),
        "with_comparative": sum(1 for s in sentences if s.get("comparatives")),
        "with_coordination": sum(1 for s in sentences if s.get("coordinated_clauses")),
        "predicate_arguments": sum(len(s.get("predicate_arguments") or [])
                                   for s in sentences),
        "noun_phrases": sum(len(s.get("noun_phrases") or []) for s in sentences),
        "derived_by": "parser",
        "validated": False,
    }


def pattern_statistics(patterns: list[dict[str, Any]]) -> dict[str, Any]:
    """How many patterns there are, and how many of them recur.

    `recurring_by_level` counts the pattern ids shared by more than one
    sentence. That number is the point of the abstraction: a structure two
    sentences share is a candidate for a rule, and one nobody shares is a
    sentence.
    """
    available = [pattern for pattern in patterns if pattern.get("available")]
    recurring: dict[str, int] = {}
    for level in corpus_patterns.LEVELS:
        counts = Counter(pattern["pattern_id"] for pattern in available
                         if pattern["level"] == level)
        recurring[level] = sum(1 for count in counts.values() if count > 1)
    return {
        "patterns": len(patterns),
        "available": len(available),
        "by_level": dict(Counter(pattern["level"] for pattern in patterns)),
        "available_by_level": dict(Counter(pattern["level"] for pattern in available)),
        "distinct_by_level": {level: len({pattern["pattern_id"] for pattern in available
                                          if pattern["level"] == level})
                              for level in corpus_patterns.LEVELS},
        "recurring_by_level": recurring,
        "validated": sum(1 for pattern in available if pattern.get("validated")),
        "unavailable_reasons": dict(Counter(pattern.get("reason") for pattern in patterns
                                            if not pattern.get("available"))),
    }


def _shared_passages(sentences: list[dict[str, Any]]) -> int:
    counts: Counter = Counter()
    for sentence in sentences:
        counts.update(sentence.get("passage_ids") or [])
    return sum(1 for count in counts.values() if count > 1)


def manifest(collected: dict[str, Any], *, files: list[dict[str, Any]] | None = None,
             include_text: bool = True, with_drafts: bool = False,
             window: int = 600, note: str | None = None) -> dict[str, Any]:
    """The manifest: what produced this corpus, what is in it, and what is missing."""
    return {
        "format": MANIFEST_FORMAT,
        "export_format": EXPORT_FORMAT,
        "exported_at": corpus.now(),
        "note": note,
        "versions": {
            "corpus": corpus.CORPUS_FORMAT,
            "text": corpus_text.TEXT_VERSION,
            "extractor": corpus.EXTRACTOR_VERSION,
            "review_state": review_state.STATE_FORMAT,
            "annotation_envelope": review_state.ANNOTATION_FORMAT,
            "freshness_rule": review_state.FRESHNESS_RULE,
            "records": {"document": corpus.DOCUMENT_FORMAT, "passage": corpus.PASSAGE_FORMAT,
                        "interstitial_sentence": corpus.SENTENCE_FORMAT,
                        "annotation": corpus.ANNOTATION_FORMAT,
                        "extraction_run": corpus.RUN_FORMAT,
                        "alignment": corpus_align.RECORD_FORMAT,
                        "parse": corpus_parse.ANALYSIS_FORMAT,
                        "token": corpus_parse.TOKEN_FORMAT,
                        "parse_sentence": corpus_parse.SENTENCE_FORMAT,
                        "pattern": corpus_patterns.PATTERN_FORMAT,
                        "coverage": corpus.COVERAGE_FORMAT},
            "linguistic_analysis": corpus_parse.PARSE_VERSION,
            "pattern_abstraction": corpus_patterns.PATTERN_VERSION,
            "controlled_language": corpus_cnl.CNL_FORMAT,
            "cnl_grammar": corpus_cnl.GRAMMAR_VERSION,
            "cnl_registry": corpus_cnl.REGISTRY_VERSION,
            "alignment": corpus_align.ALIGNMENT_FORMAT,
        },
        "schemas": sorted({json.dumps(run.get("schema") or {}, sort_keys=True)
                           for run in collected["extraction_runs"]}),
        "options": {"include_text": include_text, "with_drafts": with_drafts,
                    "context_window": window},
        "vocabularies": {
            "sentence_review": ["pending", "verified", "ignored"],
            "review_status": list(corpus.REVIEW_STATUSES),
            "revision_agents": list(corpus.AGENTS) + [None],
            "revision_actions": list(corpus.ACTIONS),
            "coverage_status": list(corpus.COVERAGE_STATUSES),
            "passage_resolution": ["exact", "whitespace", "fuzzy", "not_found", "empty"],
            "alignment_roles": corpus_align.ROLES,
            "alignment_operations": {name: entry["evidence"]
                                     for name, entry in corpus_align.OPERATIONS.items()},
            "alignment_evidence_class": list(corpus_align.EVIDENCE_CLASSES),
            "alignment_status": list(corpus_align.STATUSES),
            "pattern_levels": {level: list(corpus_patterns.LEVEL_INPUTS[level])
                               for level in corpus_patterns.LEVELS},
            "argument_roles": sorted({role for role, _ in
                                      corpus_parse.ARGUMENT_ROLES.values()}),
            "cnl_predicates": corpus_cnl.registry()["predicates"],
            "cnl_modalities": sorted(corpus_cnl.MODALITIES),
            "cnl_context_keys": sorted(corpus_cnl.CONTEXT_KEYS),
            "cnl_parse_status": list(corpus_cnl.STATUSES),
            "cnl_grounding_status": list(corpus_cnl.GROUNDING_STATUSES),
        },
        "parser_limitations": list(corpus_parse.LIMITATIONS),
        "statistics": statistics(collected),
        "files": files or [],
        "errors": collected.get("errors") or [],
    }


README = """# Interstitial sentences parallel corpus

One JSON object per line, UTF-8, no trailing commas, nothing application-specific
needed to read it:

```python
import json
rows = [json.loads(line) for line in open("interstitial_sentences.jsonl", encoding="utf-8")]
```

## Files

| file | one line is |
|---|---|
| `manifest.json` | what produced this corpus, every schema and pipeline version, and the dataset statistics |
| `documents.jsonl` | one source document: its persistent id, its DOI if one was established, content hashes, the text extraction version, and the canonical text itself |
| `extraction_runs.jsonl` | one extraction run: run id, model and generation parameters, the exact prompt, timestamps, pipeline and schema versions |
| `passages.jsonl` | one source passage: character offsets into the canonical text, the document's own characters, and the quotation it was located from |
| `interstitial_sentences.jsonl` | one normalized interstitial sentence, its source passages with surrounding context, its review state and its full revision history |
| `annotations.jsonl` | one structured knowledge representation fitted to a sentence, with its validation, terminology and review state |
| `coverage.jsonl` | one paragraph of one document, and what became of it |

## Offsets

Every offset is a half-open `[start, end)` character range into that document's
canonical text, which is `documents.jsonl`'s `text.content` (when the corpus was
exported with the text). `text.sha256` is the SHA-256 of that string, UTF-8
encoded; check it before trusting an offset:

```python
import hashlib
assert hashlib.sha256(doc["text"]["content"].encode()).hexdigest() == doc["text"]["sha256"]
assert doc["text"]["content"][p["start"]:p["end"]] == p["text"]
```

A passage whose `resolution.verbatim` is false was located fuzzily or not at
all: `start` and `end` are then the closest match or `null`, and `quotation`
holds what the model actually wrote.

## Identifiers

Derived from content, so the same document gives the same ids anywhere:
`doc:<16 hex>` is the SHA-256 prefix of the PDF, `<doc>/s3/p2/t1` is a section,
paragraph and sentence of its canonical text, `<doc>@10422-10610` is a passage,
and `isent:<16 hex>` is one interstitial sentence - stable across every later
edit of its wording.

## Many-to-many

A sentence cites `passage_ids`, a list. A passage is stored once and is shared
by every sentence that resolves to the same characters. Join on `passage_id`,
never on position.

## Alignments

`alignments.jsonl` is the transformation layer: one line per semantic role of
one sentence, saying which characters of the article became which characters of
the sentence and what was done to them.

- `source_spans[]` carry `start`, `end`, `passage_id` and the article's own
  `text`, so they join to `passages.jsonl` and resolve against the canonical
  text exactly as any other passage does. Several spans are normal, including
  spans from different sentences of the article.
- `sentence_spans[]` are the normalized side: `start` and `end` are offsets
  into that sentence's `sentence` field in `interstitial_sentences.jsonl`.
- `operations[]` are from a controlled vocabulary the manifest lists with each
  operation's `evidence` class. They are what the model *said* it did:
  proposals, checked afterwards by code.
- `evidence_class` is the one field to filter on first. `copied` and
  `explicated` are supported by the source spans; `inferred` means the sentence
  asserts more than they state. `status` is the deterministic verdict:
  `valid`, `unverified` (a check disagreed with a label, or a span matched only
  fuzzily) or `invalid` (a quotation that is not in the article, or a span in
  neither text).
- `implicit: true` with no source spans is a role the sentence carries that the
  article does not state. It is recorded that way on purpose: no source span was
  invented to fill it.
- `problems[]` names every check that fired, and the sentence record's
  `alignment.problems` adds the sentence-level ones: a dropped hedge, added
  certainty, changed negation, or causal wording over an association.

An alignment is evidence about one wording. `sentence_revision` says which, and
`alignment_status` says whether it still describes the sentence as exported.

## Negatives

`coverage.jsonl` says what became of every paragraph the runs could have drawn
a sentence from. The statuses are deliberately unequal in strength:
`confirmed_absent` means a person read the paragraph and found no relevant
finding; `no_findings_reported` means only that a completed run said nothing
about it; `out_of_scope` means no run was given that section; `extraction_failed`
means the run over it failed; `unreviewed` means nothing has read it, or that
what a run read was never recorded. Treat only `confirmed_absent` as a labelled
negative.

## Historical records

A paper annotated before this corpus existed keeps its real text, offsets and
review history, and carries `gaps` naming each piece of provenance that was
never recorded; `provenance_complete` is then false and a reconstructed run id
is marked `reconstructed: true`. Nothing was filled in to make those records
look complete. Filter on `provenance_complete` when an experiment needs runs it
can reproduce.
"""


def write(papers: Iterable[tuple[dict[str, Any], Path]], out: Path, *, with_drafts: bool = False,
          window: int = 600, include_text: bool = True,
          note: str | None = None) -> dict[str, Any]:
    """Write the corpus to `out` as JSONL plus a manifest. Returns the manifest.

    The manifest is written last and carries each file's line count and SHA-256,
    so a truncated export is detectable rather than merely smaller.
    """
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    collected = collect(papers, with_drafts=with_drafts, window=window, include_text=include_text)
    files = []
    for name, filename in FILES:
        path = out / filename
        digest = hashlib.sha256()
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            for record in collected[name]:
                text = line(record)
                handle.write(text)
                digest.update(text.encode("utf-8"))
        files.append({"file": filename, "record_type": name, "lines": len(collected[name]),
                      "bytes": path.stat().st_size, "sha256": digest.hexdigest()})
    (out / "README.md").write_text(README, encoding="utf-8", newline="\n")
    report = manifest(collected, files=files, include_text=include_text, with_drafts=with_drafts,
                      window=window, note=note)
    (out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8", newline="\n")
    return report


def stream(papers: Iterable[tuple[dict[str, Any], Path]], *, with_drafts: bool = False,
           window: int = 600, include_text: bool = True,
           note: str | None = None) -> Iterator[str]:
    """The same corpus as one JSONL stream, manifest first, `record_type` on every line.

    The manifest cannot carry per-file hashes here, because there are no files;
    it carries the record counts instead, which is what a reader of a single
    stream can check.
    """
    collected = collect(papers, with_drafts=with_drafts, window=window, include_text=include_text)
    counts = [{"record_type": name, "lines": len(collected[name])} for name, _ in FILES]
    report = manifest(collected, files=counts, include_text=include_text, with_drafts=with_drafts,
                      window=window, note=note)
    yield line({"record_type": "manifest", **report})
    for name, _ in FILES:
        for record in collected[name]:
            yield line({"record_type": name, **record})


def dumps(papers: Iterable[tuple[dict[str, Any], Path]], **options: Any) -> bytes:
    return "".join(stream(papers, **options)).encode("utf-8")
