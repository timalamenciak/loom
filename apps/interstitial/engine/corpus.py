"""The parallel corpus: scientific prose, interstitial sentences, and what links them.

This is the evidence layer of the tool. The annotation workflow (`review_state`,
`warp_pipeline`) answers "is this annotation ready?"; the corpus answers "what
exactly was read, what was written about it, by what, when, and what happened to
it afterwards" - the record a deterministic extractor can later be trained and
measured against.

One paper's corpus lives under `state["corpus"]`, beside the findings, and holds
only what cannot be recomputed:

| key | what it is |
|---|---|
| `document` | the document's persistent identity and its canonical text: ids, DOI, content hashes, the text extraction version, structure counts |
| `runs` | one record per extraction (or annotation) run: run id, model, exact prompt, generation parameters, timestamps, pipeline and schema versions |
| `passages` | the source passages the runs quoted, by passage id: offsets into the canonical text, how they were located, which section, paragraph and sentences they cover |
| `coverage` | the passage-level decisions a person made: a confirmed absence of findings, or a passage declared out of scope |
| `parse` | which parser and model analysed the paper, and the cache keys of its analyses (`corpus_parse.py`) |

Everything else is derived on demand, from the canonical text on disk and the
records above: the section/paragraph/sentence structure (`corpus_text`), each
passage's surrounding context, the coverage of every paragraph the runs saw, the
revision history of a sentence, and the links from a sentence to its structured
annotation. Deriving rather than storing means a corpus record is always read
with the current rules, nothing can go stale against the text, and `state.json`
does not grow a second copy of the paper.

Three rules hold throughout:

- **Nothing is fabricated.** A paper annotated before any of this existed gets
  its real identity, its real text and its real offsets - all of which are
  recoverable from the PDF and the quotation - and `gaps` naming every piece of
  provenance that was never recorded. A reconstructed run id says so.
- **Many-to-many.** A sentence cites a list of passages and a passage is shared
  by every sentence that resolves to the same characters, so the source side of
  the corpus is a set of passages, not one per sentence.
- **Nothing extra is asked of the reviewer.** Every field here is a by-product
  of work the reviewer was already doing. The only optional human input is
  confirming that a passage holds no finding, which is additional evidence, not
  a required step.
"""
from __future__ import annotations

import copy
import hashlib
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from apps.interstitial.engine import corpus_text, review_state
from apps.interstitial.engine.extract_findings import (
    conversion_path,
    section_depths,
    section_overview,
    split_sections,
)

CORPUS_FORMAT = "interstitial-corpus/1"
DOCUMENT_FORMAT = "corpus-document/1"
RUN_FORMAT = "corpus-extraction-run/1"
PASSAGE_FORMAT = "corpus-passage/1"
SENTENCE_FORMAT = "corpus-interstitial-sentence/1"
ANNOTATION_FORMAT = "corpus-annotation/1"
COVERAGE_FORMAT = "corpus-coverage/1"
EXTRACTOR_VERSION = "corpus-extractor/1"

CANONICAL_NAME = "canonical.txt"

# Who made a change. `None` is not a fourth kind: it is an honest gap in a
# record written before the history existed.
AGENTS = ("human", "llm", "program")

# What a revision did to the sentence or its annotation.
ACTIONS = ("generated", "corrected", "verified", "ignored", "reset", "fitted", "refitted",
           "failed", "accepted", "rejected", "migrated")

# Where a sentence or annotation stands after a revision.
REVIEW_STATUSES = ("unreviewed", "accepted", "rejected", "corrected")

# What happened to a passage the runs could have drawn a sentence from.
# `confirmed_absent` is the only one a person sets, and the only one that says a
# human looked and found nothing: `no_findings_reported` says only that a model
# did not report anything, which is a much weaker claim.
COVERAGE_STATUSES = ("yielded", "confirmed_absent", "no_findings_reported", "extraction_failed",
                     "out_of_scope", "unreviewed")
SETTABLE_COVERAGE = ("confirmed_absent", "out_of_scope", "unreviewed")

# Generation parameters worth recording, and the ones that must never be: an
# API key environment variable is a name, not a secret, but nothing is gained by
# carrying it into a published corpus either.
GENERATION_FIELDS = ("backend", "model", "temperature", "structured", "thinking", "effort",
                     "extract_max_tokens", "annotate_max_tokens", "max_tokens", "seed", "top_p")
# A prompt variable longer than this is referenced by hash rather than copied:
# the article text is already in the corpus once, as the canonical text.
VARIABLE_LIMIT = 2000


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_run_id(*, when: str | None = None) -> str:
    """A run is an event, so its id is the moment plus enough randomness.

    Two runs of the same paper with the same model in the same second are a real
    possibility on a retry, and they are different runs.
    """
    stamp = re.sub(r"[-:]|\.\d+", "", (when or now())).replace("+0000", "Z")
    return f"run:{stamp}-{secrets.token_hex(4)}"


def reconstructed_run_id(document: dict[str, Any], extraction: dict[str, Any] | None) -> str:
    """A label for the one run that produced a paper's saved findings.

    A paper extracted before run records existed had exactly one extraction, and
    its findings need something to point at. This is that something, derived
    from what was saved so it is the same every time it is computed, and marked
    `reconstructed` wherever it appears so it is never read as a recorded id.
    """
    material = "|".join(str((extraction or {}).get(key)) for key in
                        ("prompt_version", "code_version", "conversion", "predicate_group"))
    scope = f"{document.get('doc_id')}|{document.get('text_id')}"
    return "run:reconstructed:" + digest(f"{scope}|{material}")[:12]


def sentence_id(doc_id: str, run_id: str, finding_id: str) -> str:
    """The persistent identifier of one interstitial sentence.

    Derived from the document, the run that generated it and the finding id it
    was given, so it survives every later edit of the wording: the revision
    history, not the identifier, is where a correction shows up.
    """
    return "isent:" + digest(f"{doc_id}|{run_id}|{finding_id}")[:16]


# --- the canonical text --------------------------------------------------------------------

def corpus_dir(directory: Path) -> Path:
    return Path(directory) / "corpus"


def canonical_path(directory: Path) -> Path:
    return corpus_dir(directory) / CANONICAL_NAME


def markdown_path(directory: Path, conversion: str | None) -> Path:
    """The conversion cache the paper was actually read from."""
    return conversion_path(Path(directory) / "article.docling.md", conversion or "flat")


def docling_version() -> str | None:
    try:
        from importlib.metadata import version
        return version("docling")
    except Exception:
        return None


def write_canonical(directory: Path, markdown: str) -> tuple[str, str]:
    """Write the canonical text beside the article. Returns (text, sha256).

    Written once and never rewritten in place: a canonical text whose offsets
    are already recorded is not a file to edit. A conversion that really does
    change the text changes its hash, which the document record then reports as
    a mismatch rather than silently repointing every offset.
    """
    text = corpus_text.canonicalize(markdown)
    path = canonical_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    return text, corpus_text.text_sha256(text)


def read_canonical(directory: Path, state: dict[str, Any] | None = None) -> str | None:
    """The canonical text of a paper, from `corpus/canonical.txt` or the cache.

    A paper whose corpus was never built still has its conversion cache, which
    is the same text; canonicalizing it here means an offset can be checked
    without writing anything.
    """
    path = canonical_path(directory)
    if path.is_file():
        return path.read_text(encoding="utf-8")
    conversion = (state or {}).get("converted_with") or (state or {}).get("conversion")
    cache = markdown_path(directory, conversion)
    if cache.is_file():
        return corpus_text.canonicalize(cache.read_text(encoding="utf-8"))
    for candidate in sorted(Path(directory).glob("article.docling*.md")):
        return corpus_text.canonicalize(candidate.read_text(encoding="utf-8"))
    return None


def section_metadata(text: str, state: dict[str, Any] | None,
                     count: int) -> tuple[list[str | None], list[str | None], list[bool], list[str]]:
    """Per-section keys, roles and the reviewer's include flags, plus any gaps.

    The paper's saved section list is preferred, because it is what the reviewer
    saw and chose from; it is used only when it lines up one-for-one with the
    canonical text's sections, and the mismatch is reported rather than zipped
    over.
    """
    saved = (state or {}).get("sections") or []
    gaps: list[str] = []
    if len(saved) == count and all(isinstance(entry, dict) for entry in saved):
        return ([entry.get("section") for entry in saved],
                [entry.get("role") for entry in saved],
                [bool(entry.get("include")) for entry in saved], gaps)
    if saved:
        gaps.append(f"the paper's saved section list has {len(saved)} sections and its canonical "
                    f"text has {count}; section keys, roles and the section choice were recomputed")
    else:
        gaps.append("no section list was saved for this paper; section keys and roles were "
                    "recomputed and the section choice is unknown")
    sections = split_sections(text)
    depths = section_depths(text)
    overview = section_overview(sections, depths)
    return ([entry["section"] for entry in overview], [entry["role"] for entry in overview],
            [bool(entry["include"]) for entry in overview], gaps)


def load_structure(directory: Path, state: dict[str, Any]) -> dict[str, Any] | None:
    """The canonical text's structure, with the paper's own section metadata."""
    text = read_canonical(directory, state)
    if text is None:
        return None
    doc_id = (((state.get("corpus") or {}).get("document") or {}).get("doc_id")
              or corpus_text.document_id(text=text, fallback=state.get("id")))
    keys, roles, include, gaps = section_metadata(text, state, len(corpus_text._regions(text)))
    found = corpus_text.structure(text, corpus_text.text_id(text), section_keys=keys, roles=roles)
    for section, chosen in zip(found["sections"], include):
        section["include"] = chosen
    return {**found, "text": text, "doc_id": doc_id, "gaps": gaps}


# --- the document record -------------------------------------------------------------------

def document_record(directory: Path, state: dict[str, Any], *, markdown: str | None = None,
                    conversion: str | None = None) -> dict[str, Any]:
    """The document's persistent identity and the text every offset means.

    Idempotent: called again on the same paper and the same text it returns the
    same record, with `updated` refreshed. The DOI and the CAMO `document_id`
    are copied from the bibliographic lookup when it found them, and are absent
    when it did not; neither is guessed from the filename.
    """
    directory = Path(directory)
    pdf = directory / "article.pdf"
    pdf_bytes = pdf.read_bytes() if pdf.is_file() else None
    conversion = conversion or state.get("converted_with") or state.get("conversion")
    if markdown is None:
        text = read_canonical(directory, state)
    else:
        text, _ = write_canonical(directory, markdown)
    gaps: list[str] = []
    if text is None:
        gaps.append("this paper has no converted text, so the canonical text, its structure and "
                    "every character offset are unavailable until it is converted")
    else:
        write_canonical(directory, text)
    doc_id = corpus_text.document_id(pdf_bytes=pdf_bytes, text=text, fallback=state.get("id"))
    if pdf_bytes is None:
        gaps.append("the article PDF is not stored with this paper, so the document id is derived "
                    + ("from its text, not from the document itself" if text is not None
                       else "from the local paper id and means nothing outside this installation"))
    record = (state.get("corpus") or {}).get("document") or {}
    source = (state.get("source_document") or {}).get("record") or {}
    if not source.get("doi"):
        gaps.append("no DOI was established for this document")
    structure = counts = None
    if text is not None:
        keys, roles, _, section_gaps = section_metadata(text, state, len(corpus_text._regions(text)))
        gaps += section_gaps
        structure = corpus_text.structure(text, corpus_text.text_id(text),
                                          section_keys=keys, roles=roles)
        counts = {key: len(structure[key]) for key in ("sections", "paragraphs", "sentences")}
    return {
        "format": DOCUMENT_FORMAT,
        "doc_id": doc_id,
        "text_id": corpus_text.text_id(text) if text is not None else None,
        "paper_id": state.get("id"),
        "doi": source.get("doi"),
        "document_id": source.get("document_id") or source.get("doi"),
        # Bibliographic metadata the corpus-level analyses compare across
        # (corpus_discover.py): the journal and year as Crossref gave them, or
        # absent, which is itself the answer to "where metadata permits".
        "journal": source.get("journal"),
        "year": source.get("year"),
        "filename": state.get("filename"),
        "citation": state.get("citation"),
        "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest() if pdf_bytes is not None else None,
        "pdf_bytes": len(pdf_bytes) if pdf_bytes is not None else None,
        "text": {
            "version": corpus_text.TEXT_VERSION,
            "text_id": corpus_text.text_id(text) if text is not None else None,
            "path": str(canonical_path(directory).relative_to(directory)).replace("\\", "/")
                    if text is not None else None,
            "sha256": corpus_text.text_sha256(text) if text is not None else None,
            "characters": len(text) if text is not None else None,
            "conversion": conversion,
            "extractor": {"version": EXTRACTOR_VERSION, "converter": "docling",
                          "converter_version": docling_version(), "heading_levels": conversion},
            "extracted_at": record.get("text", {}).get("extracted_at") or now(),
        },
        "structure": {"version": corpus_text.TEXT_VERSION, **(counts or {})},
        "section_offsets": [{key: section[key] for key in
                             ("id", "index", "heading", "depth", "section", "role", "start", "end",
                              "body_start", "body_end", "characters", "words", "text_sha256")}
                            for section in (structure or {}).get("sections") or []],
        "gaps": sorted(set(gaps)),
        "created": record.get("created") or now(),
        "updated": now(),
    }


def ensure(state: dict[str, Any], directory: Path | None = None, *, markdown: str | None = None,
           conversion: str | None = None) -> dict[str, Any]:
    """The paper's corpus block, created or refreshed in place. Idempotent.

    Safe on a paper that has nothing to build from: the document record then
    says so in `gaps` and the rest stays empty, rather than the call failing and
    taking a conversion or an export down with it.
    """
    block = state.setdefault("corpus", None) or {}
    block.setdefault("format", CORPUS_FORMAT)
    block.setdefault("runs", [])
    block.setdefault("passages", {})
    block.setdefault("coverage", {})
    # The linguistic analysis summary (corpus_parse.py). The analyses
    # themselves are a pure function of the text and the parser version, so
    # they live in a content-addressed cache beside the article and only what
    # was analysed, with which parser, is kept here.
    block.setdefault("parse", None)
    if directory is not None:
        block["document"] = document_record(directory, state, markdown=markdown,
                                            conversion=conversion)
    else:
        block.setdefault("document", None)
    state["corpus"] = block
    return block


def doc_id_of(state: dict[str, Any]) -> str:
    document = (state.get("corpus") or {}).get("document") or {}
    return document.get("doc_id") or corpus_text.document_id(fallback=state.get("id") or "unknown")


# --- extraction runs -----------------------------------------------------------------------

def prompt_record(stage_id: str, version: str, stage: str, system: str, user_template: str,
                  variables: dict[str, Any], rendered_user: str | None = None) -> dict[str, Any]:
    """The exact prompt a run sent, in a form that keeps the corpus small.

    The system prompt and the user template are kept verbatim. Each filled
    variable is kept verbatim too, unless it is long - the article text is, and
    it is already in the corpus once as the canonical text - in which case it is
    referenced by its hash and length. `rendered_sha256` is the hash of the
    whole prompt as sent, so the exact bytes can still be verified against a
    re-rendering from the canonical text and `sections_sent`.
    """
    values: dict[str, Any] = {}
    for key, value in (variables or {}).items():
        text = "" if value is None else str(value)
        if len(text) > VARIABLE_LIMIT:
            values[key] = {"elided": True, "characters": len(text), "sha256": digest(text)}
        else:
            values[key] = text
    rendered = (system or "") + "\n\n" + (rendered_user or "")
    return {"id": stage_id, "version": version, "stage": stage, "system": system,
            "user_template": user_template, "variables": values,
            "system_sha256": digest(system or ""), "user_sha256": digest(rendered_user or ""),
            "rendered_sha256": digest(rendered)}


def generation_record(profile: dict[str, Any] | None, step: str = "extract") -> dict[str, Any]:
    """The generation parameters, with the defaults the caller would apply made explicit."""
    profile = profile or {}
    record = {key: profile[key] for key in GENERATION_FIELDS if profile.get(key) is not None}
    record.setdefault("backend", profile.get("backend", "ollama"))
    record.setdefault("temperature", 0)
    record.setdefault("structured", True)
    if "max_tokens" not in record:
        default = 64000 if step == "extract" else 32000
        record["max_tokens"] = profile.get(f"{step}_max_tokens", default)
    return record


def extraction_run(state: dict[str, Any], *, run_id: str | None = None, kind: str = "extraction",
                   started_at: str | None = None, completed_at: str | None = None,
                   status: str = "completed", error: str | None = None,
                   prompt: dict[str, Any] | None = None, generation: dict[str, Any] | None = None,
                   call: dict[str, Any] | None = None, scope: dict[str, Any] | None = None,
                   pipeline: dict[str, Any] | None = None, schema: dict[str, Any] | None = None,
                   produced: Iterable[str] = (), reconstructed: bool = False,
                   gaps: Iterable[str] = ()) -> dict[str, Any]:
    """One run record. Everything it does not know is absent and listed in `gaps`."""
    document = (state.get("corpus") or {}).get("document") or {}
    return {
        "format": RUN_FORMAT, "run_id": run_id or new_run_id(when=started_at), "kind": kind,
        "doc_id": document.get("doc_id") or doc_id_of(state), "paper_id": state.get("id"),
        "text_id": document.get("text_id"),
        "text_sha256": (document.get("text") or {}).get("sha256"),
        # Neither time is filled in for a caller that does not know it: a run
        # whose clock was never recorded says so in `gaps`.
        "started_at": started_at, "completed_at": completed_at,
        "status": status, "error": error,
        "pipeline": {"tool": "interstitial-sentences-tool",
                     "state_format": review_state.STATE_FORMAT, "corpus_format": CORPUS_FORMAT,
                     "text_version": corpus_text.TEXT_VERSION, **(pipeline or {})},
        "schema": schema or {"kind": review_state.annotation_kind(state),
                             "dependency": (state.get("schema") or {}).get("dependency")},
        "prompt": prompt, "generation": generation, "call": call, "scope": scope or {},
        "produced": list(produced), "reconstructed": bool(reconstructed),
        "gaps": sorted(set(gaps)),
    }


def record_run(state: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
    """Append a run, replacing one with the same id (a retry that finished)."""
    block = ensure(state)
    runs = [existing for existing in block["runs"] if existing.get("run_id") != run["run_id"]]
    runs.append(run)
    block["runs"] = runs
    return run


def run_of(state: dict[str, Any], finding: dict[str, Any]) -> dict[str, Any] | None:
    """The run that generated a finding, by the id the finding carries."""
    wanted = finding.get("run_id")
    for run in (state.get("corpus") or {}).get("runs") or []:
        if run.get("run_id") == wanted:
            return run
    return None


def latest_extraction_run(state: dict[str, Any]) -> dict[str, Any] | None:
    runs = [run for run in (state.get("corpus") or {}).get("runs") or []
            if run.get("kind") == "extraction"]
    return runs[-1] if runs else None


# --- passages ------------------------------------------------------------------------------

def passage_record(text: str, structure: dict[str, Any], quotation: str, *,
                   doc_id: str | None = None,
                   section_cited: str | None = None) -> dict[str, Any]:
    """One source passage: where a quotation sits, and what it sits inside.

    The passage's `text` is the canonical text's own characters, not the
    quotation as the model wrote it; the quotation is kept beside it so a
    rewritten or mis-transcribed quotation is visible rather than smoothed over.
    """
    return passage_at(text, structure, corpus_text.locate(text, quotation), quotation,
                      doc_id=doc_id, section_cited=section_cited)


def passage_at(text: str, structure: dict[str, Any], found: dict[str, Any], quotation: str, *,
               doc_id: str | None = None,
               section_cited: str | None = None) -> dict[str, Any]:
    """The same record from a location already worked out.

    The alignment layer searches inside the stretch of article the model was
    shown before it searches the whole document, so it arrives with offsets in
    hand; building the record in one place keeps a passage the same shape
    whoever found it.
    """
    start, end = found["start"], found["end"]
    placed = start is not None and end is not None
    paragraph = corpus_text.unit_at(structure["paragraphs"], start, end) if placed else None
    section = corpus_text.unit_at(structure["sections"], start, end) if placed else None
    sentences = corpus_text.units_between(structure["sentences"], start, end) if placed else []
    return {
        "format": PASSAGE_FORMAT,
        "passage_id": corpus_text.passage_id(structure["text_id"], start, end) if placed else None,
        "doc_id": doc_id, "text_id": structure["text_id"],
        "start": start, "end": end,
        "text": text[start:end] if placed else None,
        "text_sha256": corpus_text.text_sha256(text[start:end]) if placed else None,
        "quotation": quotation,
        "resolution": {"mode": found["mode"], "ratio": found["ratio"],
                       "verbatim": found["mode"] in ("exact", "whitespace")},
        "section_id": (section or {}).get("id"),
        "section_index": (section or {}).get("index"),
        "section": (section or {}).get("section"),
        "section_heading": (section or {}).get("heading"),
        "section_cited": section_cited,
        "paragraph_id": (paragraph or {}).get("id"),
        "sentence_ids": [unit["id"] for unit in sentences],
    }


def finding_spans(finding: dict[str, Any]) -> list[dict[str, Any]]:
    """Every source passage a finding quotes, as a list even when there is one.

    A finding carries one `source_span` today and WARP statements carry a
    `source_spans` list, so both are read: a sentence synthesized from two
    places in a paper is a sentence with two source passages, and the corpus
    holds it without a schema change.
    """
    spans: list[dict[str, Any]] = []
    single = finding.get("source_span")
    if isinstance(single, dict) and single.get("text"):
        spans.append(single)
    for span in finding.get("source_spans") or []:
        if isinstance(span, dict) and span.get("text"):
            spans.append(span)
    envelope = finding.get("annotation")
    if isinstance(envelope, dict):
        for group in ((envelope.get("fragment") or {}).get("records") or {}).values():
            for record in group if isinstance(group, list) else []:
                for span in (record or {}).get("source_spans") or []:
                    if isinstance(span, dict) and span.get("text"):
                        spans.append(span)
    seen, out = set(), []
    for span in spans:
        key = (span.get("text"), span.get("section"))
        if key not in seen:
            seen.add(key)
            out.append(span)
    return out


def resolve_passages(state: dict[str, Any], structure: dict[str, Any],
                     findings: Iterable[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Resolve every finding's quotations against the canonical text, and store them.

    Each finding gains `passage_ids`, the list it cites; the passages themselves
    are stored once in the paper's corpus block, so two findings quoting the
    same sentence share one passage record. A quotation that cannot be placed
    gets a record with no offsets and `resolution.mode` saying why, which is a
    fact about the extraction worth keeping.
    """
    block = ensure(state)
    doc_id = structure.get("doc_id") or doc_id_of(state)
    text = structure["text"]
    unplaced = 0
    for finding in (findings if findings is not None else state.get("findings") or []):
        ids: list[str] = []
        unresolved: list[dict[str, Any]] = []
        for span in finding_spans(finding):
            record = passage_record(text, structure, span.get("text", ""), doc_id=doc_id,
                                    section_cited=span.get("section"))
            if record["passage_id"] is None:
                unplaced += 1
                unresolved.append({"quotation": record["quotation"],
                                   "resolution": record["resolution"]})
                continue
            block["passages"][record["passage_id"]] = record
            if record["passage_id"] not in ids:
                ids.append(record["passage_id"])
        finding["passage_ids"] = ids
        if unresolved:
            finding["unresolved_spans"] = unresolved
        else:
            finding.pop("unresolved_spans", None)
    return {"passages": len(block["passages"]), "unplaced": unplaced}


def passages_of(state: dict[str, Any], finding: dict[str, Any]) -> list[dict[str, Any]]:
    stored = (state.get("corpus") or {}).get("passages") or {}
    return [stored[identifier] for identifier in finding.get("passage_ids") or []
            if identifier in stored]


# --- revision history ----------------------------------------------------------------------

def log_revision(finding: dict[str, Any], *, action: str, agent: str | None, by: str | None = None,
                 note: str = "", before: Any = None, after: Any = None,
                 status: str | None = None, at: str | None = None) -> dict[str, Any]:
    """Append one revision to a finding's own history, never overwriting.

    The history is the finding's, not the annotation's: an annotation keeps its
    own drafts, manual edits and acceptance in its envelope, and `revisions`
    reads both together.
    """
    if agent is not None and agent not in AGENTS:
        raise ValueError(f"agent must be one of {AGENTS} or None, not {agent!r}")
    if status is not None and status not in REVIEW_STATUSES:
        raise ValueError(f"status must be one of {REVIEW_STATUSES}, not {status!r}")
    entry = {"at": at or now(), "action": action, "agent": agent, "by": by,
             "revision": finding.get("revision", 0), "status": status, "note": note or None}
    if before is not None or after is not None:
        entry["before"], entry["after"] = before, after
    finding.setdefault("revisions", []).append(entry)
    return entry


def sentence_review_status(review: str | None) -> str:
    return {"verified": "accepted", "ignored": "rejected"}.get(review or "", "unreviewed")


def revisions(state: dict[str, Any], finding: dict[str, Any]) -> list[dict[str, Any]]:
    """The whole history of one interstitial sentence and its annotation, in order.

    Built from what was kept, never from what would be plausible: the generated
    wording, the finding's own revision log, the annotation's drafts, its manual
    edits, its failed retries and its acceptances. A paper whose sentence was
    edited before the log existed shows that revision with no agent and no time,
    and says so in `note` - that gap is a fact about the record.
    """
    out: list[dict[str, Any]] = []
    run = run_of(state, finding)
    generated_at = (run or {}).get("completed_at")
    out.append({"at": generated_at, "target": "sentence", "action": "generated", "agent": "llm",
                "by": ((run or {}).get("generation") or {}).get("model"), "revision": 0,
                "status": "unreviewed", "text": finding.get("original_sentence"),
                "note": None if generated_at else "the extraction run's time was not recorded"})
    logged = finding.get("revisions") or []
    for entry in logged:
        out.append({**entry, "target": entry.get("target", "sentence")})
    if not logged and finding.get("revision", 0):
        out.append({"at": None, "target": "sentence", "action": "corrected", "agent": None,
                    "by": None, "revision": finding.get("revision"),
                    "status": "corrected", "text": finding.get("sentence"),
                    "note": "this sentence was edited before the revision history existed; "
                            "who changed it, when, and the wording in between were not kept"})
    if not logged and finding.get("review") in ("verified", "ignored"):
        out.append({"at": None, "target": "sentence",
                    "action": "verified" if finding["review"] == "verified" else "ignored",
                    "agent": None, "by": None, "revision": finding.get("revision", 0),
                    "status": sentence_review_status(finding.get("review")),
                    "note": "the sentence review was recorded before the revision history "
                            "existed; who decided it and when were not kept"})
    envelope = finding.get("annotation")
    if isinstance(envelope, dict):
        out += annotation_revisions(envelope)
    return _in_order(out)


def _in_order(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Revisions in time order, with undated ones kept where they belong.

    A revision whose time was never recorded cannot be sorted by it, and
    pushing all of them to one end would read as a false claim about when they
    happened. Each takes the time of the last dated revision before it in the
    order they were collected - generation, then the sentence's own history,
    then the annotation's - which is the order they can only have happened in.
    """
    keyed, last = [], ""
    for position, entry in enumerate(entries):
        if entry.get("at"):
            last = entry["at"]
        keyed.append(((last, position), entry))
    return [entry for _, entry in sorted(keyed, key=lambda pair: pair[0])]


def annotation_revisions(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    """The annotation's own history, from the envelope that never overwrites it."""
    out: list[dict[str, Any]] = []
    # A legacy CAMO envelope's `model` is the profile name as a string; a WARP
    # envelope's is the profile itself.
    recorded = envelope.get("model")
    model = recorded if isinstance(recorded, str) else (recorded or {}).get("model")
    legacy = envelope.get("format") != "interstitial-annotation/1"
    if legacy:
        out.append({"at": envelope.get("created"), "target": "annotation",
                    "action": "failed" if envelope.get("error") else "fitted", "agent": "llm",
                    "by": model,
                    "revision": envelope.get("revision"), "status": "unreviewed",
                    "note": "a legacy CAMO annotation: it keeps no draft history"})
        return out
    for draft in envelope.get("drafts") or []:
        out.append({"at": draft.get("created"), "target": "annotation", "action": "fitted",
                    "agent": "llm", "by": model, "status": "unreviewed",
                    "inputs_hash": draft.get("inputs_hash"),
                    "note": "the model's own output, kept unaltered"})
    if envelope.get("origin") == "migration":
        out.append({"at": envelope.get("created"), "target": "annotation", "action": "migrated",
                    "agent": "program", "by": envelope.get("migration", {}).get("mapping")
                    if isinstance(envelope.get("migration"), dict) else "migrate_camo.py",  # removed tool
                    "status": "unreviewed",
                    "note": "converted from a saved CAMO annotation, not fitted"})
    if envelope.get("error"):
        out.append({"at": envelope.get("created"), "target": "annotation", "action": "failed",
                    "agent": "program", "by": model, "status": "unreviewed",
                    "note": envelope["error"]})
    for attempt in envelope.get("failed_attempts") or []:
        out.append({"at": attempt.get("at"), "target": "annotation", "action": "failed",
                    "agent": "program", "by": model, "status": "unreviewed",
                    "note": attempt.get("error")})
    for edit in envelope.get("manual_edits") or []:
        out.append({"at": edit.get("at"), "target": "annotation", "action": "corrected",
                    "agent": "human", "by": edit.get("by"), "status": "corrected",
                    "note": edit.get("note") or None, "before_hash": edit.get("before_hash")})
    review = envelope.get("review") or {}
    if review.get("decision") in ("accepted", "rejected"):
        out.append({"at": review.get("at"), "target": "annotation", "action": review["decision"],
                    "agent": "human", "by": review.get("by"), "status": review["decision"],
                    "fragment_hash": review.get("fragment_hash"),
                    "inputs_hash": review.get("inputs_hash")})
    return out


# --- passage-level coverage -----------------------------------------------------------------

def set_coverage(state: dict[str, Any], unit_ids: Iterable[str], status: str, *,
                 by: str | None = None, agent: str = "human", note: str = "") -> list[str]:
    """Record a person's decision about passages that produced no sentence.

    Only `confirmed_absent` (a person read it and there is no finding in it),
    `out_of_scope` (a person judged it outside what is being annotated) and
    `unreviewed` (withdraw an earlier decision) can be set. Everything else
    follows from the runs and is derived, so it cannot be asserted here.
    """
    if status not in SETTABLE_COVERAGE:
        raise ValueError(f"status must be one of {SETTABLE_COVERAGE}, not {status!r}")
    if agent not in AGENTS:
        raise ValueError(f"agent must be one of {AGENTS}, not {agent!r}")
    block = ensure(state)
    touched = []
    for unit_id in unit_ids:
        if status == "unreviewed":
            block["coverage"].pop(unit_id, None)
        else:
            block["coverage"][unit_id] = {"status": status, "at": now(), "by": by,
                                          "agent": agent, "note": note or None}
        touched.append(unit_id)
    return touched


def coverage(state: dict[str, Any], structure: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per paragraph of the document: what became of it, and on what basis.

    A paragraph that produced a sentence is `yielded`. One a successful run read
    and said nothing about is `no_findings_reported` - a model's silence, which
    is evidence but not a confirmed absence. One a person has read and confirmed
    empty is `confirmed_absent`. A paragraph in a section no run was given is
    `out_of_scope`; one whose run failed is `extraction_failed`; one no run has
    covered at all is `unreviewed`.
    """
    block = state.get("corpus") or {}
    decisions = block.get("coverage") or {}
    runs = [run for run in block.get("runs") or [] if run.get("kind") == "extraction"]
    sent: dict[int, dict[str, Any]] = {}
    unknown_scope = []
    for run in runs:
        chosen = (run.get("scope") or {}).get("sections_sent")
        if not chosen:
            # A run that did not record what it was given cannot be read as
            # having left a section out. Saying so is the whole point of the
            # distinction between an unreviewed passage and an excluded one.
            unknown_scope.append(run)
            continue
        for entry in chosen:
            index = entry.get("index") if isinstance(entry, dict) else entry
            if isinstance(index, int):
                sent[index] = run
    failed = {run["run_id"] for run in runs if run.get("status") != "completed"}
    yielded: dict[str, list[str]] = {}
    for finding in state.get("findings") or []:
        for passage in passages_of(state, finding):
            if passage.get("paragraph_id"):
                yielded.setdefault(passage["paragraph_id"], []).append(finding["finding_id"])
    sections = {section["index"]: section for section in structure["sections"]}
    rows = []
    for paragraph in structure["paragraphs"]:
        section = sections.get(paragraph["section_index"], {})
        run = sent.get(paragraph["section_index"])
        found = yielded.get(paragraph["id"]) or []
        decision = decisions.get(paragraph["id"])
        if found:
            status, basis = "yielded", "a generated sentence quotes this paragraph"
        elif decision:
            status, basis = decision["status"], "a reviewer's decision"
        elif run is None:
            if not runs:
                status, basis = "unreviewed", "no extraction run has read this paper"
            elif unknown_scope:
                run = unknown_scope[-1]
                status, basis = ("unreviewed",
                                 "no run recorded which sections it was given, so whether this "
                                 "paragraph was read is unknown")
            else:
                status, basis = "out_of_scope", "no run was given this section"
        elif run["run_id"] in failed:
            status, basis = "extraction_failed", f"run {run['run_id']} failed"
        else:
            status, basis = ("no_findings_reported",
                             "a completed run read this section and reported nothing here")
        rows.append({
            "format": COVERAGE_FORMAT, "unit": "paragraph", "unit_id": paragraph["id"],
            "doc_id": structure.get("doc_id"), "text_id": structure.get("text_id"),
            "paper_id": state.get("id"),
            "section_id": paragraph["section_id"], "section_index": paragraph["section_index"],
            "section": section.get("section"), "section_heading": section.get("heading"),
            "section_role": section.get("role"),
            "start": paragraph["start"], "end": paragraph["end"],
            "characters": paragraph["characters"], "text_sha256": paragraph["text_sha256"],
            "status": status, "basis": basis,
            "run_id": (run or {}).get("run_id"),
            "sentence_ids": [sentence_id(doc_id_of(state), (run_of(state, finding) or {}).get(
                "run_id") or "", finding["finding_id"])
                for finding in state.get("findings") or []
                if finding["finding_id"] in found],
            "finding_ids": found,
            "reviewer": {k: decision[k] for k in ("at", "by", "agent", "note")} if decision else None,
        })
    return rows


def coverage_summary(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {status: 0 for status in COVERAGE_STATUSES}
    characters = 0
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
        characters += row["characters"]

    return {"format": COVERAGE_FORMAT, "unit": "paragraph", "paragraphs": sum(counts.values()),
            "characters": characters, "by_status": counts}


# --- links to the structured annotation -------------------------------------------------------

def statement_ids(state: dict[str, Any], finding_id: str) -> list[str]:
    """The paper-level statement ids this finding's annotation became, if assembled."""
    assembly = state.get("assembly") or {}
    mapping = assembly.get("statement_findings") or {}
    return sorted(sid for sid, owner in mapping.items() if owner == finding_id)


def annotation_record(state: dict[str, Any], finding: dict[str, Any], *,
                      freshness: dict[str, Any] | None = None,
                      with_drafts: bool = False) -> dict[str, Any] | None:
    """The structured knowledge representation this sentence was fitted to.

    Both annotation kinds are carried: a WARP `fragment` (statement drafts and
    their supporting records) or a legacy CAMO `camo_record` and wrapped
    `graph`, each with the identifiers it produced, the validation and
    terminology results, and whether a person accepted it.

    The annotation's own provenance is read from its envelope rather than from a
    run record: the envelope already holds the model it was fitted with, the
    prompt, grounding and fit versions, the dependency it was checked against
    and every call it cost, each kept per annotation because an annotation is
    refitted on its own. `generation` and `versions` here are that provenance in
    the same shape an extraction run reports it.
    """
    envelope = finding.get("annotation")
    if not isinstance(envelope, dict):
        return None
    doc = doc_id_of(state)
    run = run_of(state, finding)
    identifier = sentence_id(doc, (run or {}).get("run_id") or "", finding["finding_id"])
    kind = envelope.get("kind") or review_state.annotation_kind(state)
    record: dict[str, Any] = {
        "format": ANNOTATION_FORMAT, "sentence_id": identifier, "doc_id": doc,
        "paper_id": state.get("id"), "finding_id": finding["finding_id"], "kind": kind,
        "envelope_format": envelope.get("format") or "camo-legacy",
        "created": envelope.get("created"),
        "model": envelope.get("model"), "dependency": envelope.get("dependency"),
        "generation": generation_record(envelope["model"], "annotate")
        if isinstance(envelope.get("model"), dict) else None,
        "versions": (envelope.get("inputs") or {}).get("versions"),
        "calls": copy.deepcopy(envelope.get("calls") or []),
        "fragment_hash": envelope.get("fragment_hash"), "inputs_hash": envelope.get("inputs_hash"),
        "error": envelope.get("error"),
        "freshness": freshness,
        "exportable": bool((freshness or {}).get("exportable")),
        "review": envelope.get("review"),
        "statement_ids": statement_ids(state, finding["finding_id"]),
    }
    if envelope.get("format") == "interstitial-annotation/1":
        validation = envelope.get("validation") or {}
        grounding = envelope.get("grounding") or {}
        record.update(
            representation={"kind": "warp-fragment", "fragment": copy.deepcopy(envelope.get("fragment"))},
            validation={key: validation.get(key) for key in ("valid", "errors", "warnings", "open_items")},
            terminology={"status": grounding.get("status"),
                         "selected_terms": sorted(term.get("id", "") for term
                                                  in grounding.get("selected_terms") or [])},
            rendering=envelope.get("rendering"), residue=envelope.get("residue"),
            metrics=envelope.get("metrics"))
    else:
        result = envelope.get("result") or {}
        record.update(
            representation={"kind": "camo-record", "camo_record": copy.deepcopy(result.get("camo_record")),
                            "graph": copy.deepcopy(result.get("graph"))},
            validation={"valid": None, "checks": result.get("checks"), "fit": result.get("fit")},
            terminology={"status": (result.get("grounding") or {}).get("status"),
                         "selected_terms": sorted(term.get("id", "") for term
                                                  in (result.get("grounding") or {}).get("selected_terms") or [])},
            rendering=result.get("rosetta"), residue=None, metrics=None)
        graph_id = (result.get("graph") or {}).get("id")
        if graph_id and not record["statement_ids"]:
            record["statement_ids"] = [graph_id]
    if with_drafts:
        record["drafts"] = copy.deepcopy(envelope.get("drafts") or [])
    return record


# --- the corpus records ------------------------------------------------------------------------

def alignment_summary(finding: dict[str, Any]) -> dict[str, Any] | None:
    """The sentence's alignment record in one line, from corpus_align."""
    from apps.interstitial.engine import corpus_align
    return corpus_align.summary_for(finding)


def alignment_passages(finding: dict[str, Any]) -> list[str]:
    """The passages a sentence's alignments cite, which may go beyond its own.

    An alignment may quote a sentence the extraction never quoted - a pronoun's
    antecedent, a treatment named in the methods - so these are kept apart from
    `passage_ids`, which stays what the extraction itself quoted.
    """
    found = finding.get("alignments")
    if not isinstance(found, dict):
        return []
    ids = []
    for record in found.get("alignments") or []:
        for span in record.get("source_spans") or []:
            if span.get("passage_id") and span["passage_id"] not in ids:
                ids.append(span["passage_id"])
    return ids


def annotation_profile(state: dict[str, Any]) -> dict[str, Any] | None:
    """The model profile the paper's annotations were actually fitted with."""
    for finding in state.get("findings") or []:
        envelope = finding.get("annotation")
        if isinstance(envelope, dict) and isinstance(envelope.get("model"), dict):
            return envelope["model"]
    return None


def sentence_record(state: dict[str, Any], finding: dict[str, Any], structure: dict[str, Any], *,
                    freshness: dict[str, Any] | None = None, window: int = 600) -> dict[str, Any]:
    """One parallel-corpus record: the prose, the sentence, and everything between.

    The source side is a list of passages, each with its own offsets and the
    text around it; the target side is the interstitial sentence as it stands,
    the wording the model generated, and the history that connects them.
    """
    document = (state.get("corpus") or {}).get("document") or {}
    run = run_of(state, finding)
    run_id = (run or {}).get("run_id")
    doc = doc_id_of(state)
    text = structure["text"]
    passages = []
    for passage in passages_of(state, finding):
        passages.append({**passage,
                         "context": corpus_text.context(text, passage.get("start"),
                                                        passage.get("end"), window)})
    history = revisions(state, finding)
    gaps = list((run or {}).get("gaps") or [])
    if run is None:
        gaps.append("the extraction run that generated this sentence was not recorded")
    if not passages:
        gaps.append("none of this sentence's quotations could be placed in the canonical text, "
                    "so it has no source passage")
    return {
        "format": SENTENCE_FORMAT,
        "sentence_id": sentence_id(doc, run_id or "", finding["finding_id"]),
        "doc_id": doc, "text_id": structure.get("text_id"), "paper_id": state.get("id"),
        "finding_id": finding["finding_id"],
        "run_id": run_id, "run_reconstructed": bool((run or {}).get("reconstructed")),
        "doi": document.get("doi"), "citation": state.get("citation"),
        "sentence": finding.get("sentence"),
        "original_sentence": finding.get("original_sentence"),
        "generated_by": "llm",
        "edited": finding.get("sentence") != finding.get("original_sentence"),
        "revision": finding.get("revision", 0),
        "sentence_review": finding.get("review"),
        "review_status": sentence_review_status(finding.get("review")),
        "kind": finding.get("kind"), "topics": finding.get("topics"),
        "attribution": finding.get("attribution"), "cited_source": finding.get("cited_source"),
        "hedging": finding.get("hedging"),
        "extraction_checks": finding.get("checks"),
        "passage_ids": list(finding.get("passage_ids") or []),
        "passages": passages,
        "unresolved_quotations": finding.get("unresolved_spans") or [],
        "alignment": alignment_summary(finding),
        "alignment_passage_ids": alignment_passages(finding),
        "revisions": history,
        "annotation_status": (freshness or {}).get("status"),
        "has_annotation": isinstance(finding.get("annotation"), dict),
        "provenance_complete": not gaps,
        "gaps": sorted(set(gaps)),
    }


def records(state: dict[str, Any], directory: Path, *, with_drafts: bool = False,
            window: int = 600, include_text: bool = True) -> dict[str, Any]:
    """Every corpus record for one paper, grouped by kind.

    Nothing here is stored: it is built from the paper's corpus block, its
    findings and the canonical text, which is what makes an export reproducible
    and keeps `state.json` free of a second copy of the paper.
    """
    structure = load_structure(Path(directory), state)
    if structure is None:
        return {"documents": [], "passages": [], "sentences": [], "runs": [], "coverage": [],
                "annotations": [], "alignments": [],
                "errors": [f"{state.get('id')}: no converted text, so no corpus"]}
    block = ensure(state)
    document = dict(block.get("document") or document_record(Path(directory), state))
    if include_text:
        document = {**document, "text": {**(document.get("text") or {}),
                                         "content": structure["text"]}}
    document["gaps"] = sorted(set(list(document.get("gaps") or []) + list(structure.get("gaps") or [])))
    context = None
    if review_state.annotation_kind(state) == "warp":
        try:
            from apps.interstitial.engine import warp_pipeline
            from apps.warp.core import warp_snapshot
            # Against the model the annotation was made with, not whichever one
            # the interface is configured for today: the corpus reports what an
            # annotation's standing is, and a model changed in the dropdown
            # afterwards is not a change to the annotation.
            context = warp_pipeline.WarpPipeline(warp_snapshot.load()).context(
                state, annotation_profile(state))
        except Exception:
            context = None  # the corpus must be exportable without the WARP release
    from apps.interstitial.engine import corpus_align
    sentences, annotations, alignments = [], [], []
    for finding in state.get("findings") or []:
        freshness = review_state.freshness(state, finding, context)
        sentences.append(sentence_record(state, finding, structure, freshness=freshness,
                                         window=window))
        annotation = annotation_record(state, finding, freshness=freshness, with_drafts=with_drafts)
        if annotation is not None:
            annotations.append(annotation)
        alignments += corpus_align.records_for(
            state, finding, sentence_id=sentences[-1]["sentence_id"])
    return {
        "documents": [document],
        "passages": [block["passages"][key] for key in sorted(block["passages"])],
        "sentences": sentences,
        "runs": list(block.get("runs") or []),
        "coverage": coverage(state, structure),
        "annotations": annotations,
        "alignments": alignments,
        "errors": [],
    }


# --- registering a run, live or reconstructed -----------------------------------------------------

def run_provenance_gaps(state: dict[str, Any], extraction: dict[str, Any],
                        reconstructed: bool) -> list[str]:
    """What this run does not know about itself, said plainly.

    A live run knows all of it, so the list is normally empty; a reconstructed
    one is mostly gaps. Either way nothing is filled in to close them.
    """
    gaps: list[str] = []
    if reconstructed:
        gaps.append("the extraction run's identifier was not recorded, so it is reconstructed "
                    "from the saved extraction record and marked `reconstructed`")
        gaps.append("the run's start and finish times were not recorded; the paper directory was "
                    f"created at {state.get('created')}")
    if not extraction:
        gaps.append("no extraction record was saved for this paper: its model, prompt version and "
                    "section choice are unknown")
        return gaps
    if not extraction.get("prompt"):
        gaps.append("the exact prompt text was not recorded"
                    + (", only its version" if extraction.get("prompt_version") else ""))
    if not extraction.get("call"):
        gaps.append("the model call's usage was not recorded")
    if not extraction.get("model"):
        gaps.append("the model and its generation parameters were not recorded")
    if not extraction.get("sections_synthesized"):
        gaps.append("the run did not record which sections it was given, so no passage in this "
                    "paper can be called out of scope")
    return gaps


def run_from_extraction(state: dict[str, Any], extraction: dict[str, Any], *, run_id: str,
                        reconstructed: bool, gaps: Iterable[str],
                        produced: Iterable[str]) -> dict[str, Any]:
    """One extraction run, read off the extraction record the pipeline saved.

    The pipeline records the exact prompt from version 1 of this corpus
    onwards; before that it recorded only the prompt's version, which is what
    `prompt_version` alone becomes here - a prompt record with its id and
    version filled in and every text field absent.
    """
    prompt = extraction.get("prompt")
    if prompt is None and extraction.get("prompt_version"):
        prompt = {"id": extraction["prompt_version"], "version": extraction["prompt_version"],
                  "stage": "extract", "system": None, "user_template": None, "variables": None,
                  "system_sha256": None, "user_sha256": None, "rendered_sha256": None}
    return extraction_run(
        state, run_id=run_id, kind="extraction",
        started_at=extraction.get("started_at"), completed_at=extraction.get("completed_at"),
        status=extraction.get("status") or "completed", error=extraction.get("error"),
        prompt=prompt,
        generation=generation_record(extraction.get("model"), "extract")
        if extraction.get("model") else None,
        call=extraction.get("call"),
        scope={"conversion": extraction.get("conversion") or state.get("converted_with"),
               "sections_sent": extraction.get("sections_synthesized"),
               "characters_sent": extraction.get("characters_sent"),
               "predicate_group": extraction.get("predicate_group"),
               "sentence_type": extraction.get("sentence_type")},
        pipeline={"module": extraction.get("code_version")} if extraction.get("code_version")
        else None,
        produced=produced, reconstructed=reconstructed, gaps=gaps)


def register_extraction(state: dict[str, Any], directory: Path, *,
                        reconstructed: bool = False) -> dict[str, Any]:
    """Give the paper's current findings a run, an identity and their passages.

    The one call that connects an extraction to the corpus, used by the web app,
    the command line and the backfill alike, so a paper reaches the corpus the
    same way however it was annotated. Idempotent: run again on the same state
    it re-resolves the same passages and replaces the same run record.
    """
    directory = Path(directory)
    block = ensure(state, directory)
    extraction = state.get("extraction") or {}
    document = block.get("document") or {}
    gaps = run_provenance_gaps(state, extraction, reconstructed)
    if reconstructed:
        run_id = reconstructed_run_id(document, extraction)
    else:
        run_id = extraction.get("run_id") or new_run_id(when=extraction.get("started_at"))
    findings = state.get("findings") or []
    run = run_from_extraction(state, extraction, run_id=run_id, reconstructed=reconstructed,
                              gaps=gaps, produced=[f["finding_id"] for f in findings])
    record_run(state, run)
    if state.get("extraction") is not None:
        state["extraction"]["run_id"] = run_id
    for finding in findings:
        finding.setdefault("revisions", [])
        if reconstructed:
            finding.setdefault("run_id", run_id)
        else:
            finding["run_id"] = run_id
    structure = load_structure(directory, state)
    if structure is None:
        return {"run_id": run_id, "reconstructed": reconstructed, "findings": len(findings),
                "passages": 0, "unplaced_quotations": 0, "coverage": None,
                "gaps": sorted(set(list(gaps) + ["this paper has no converted text, so no "
                                                 "quotation could be given offsets"]))}
    resolved = resolve_passages(state, structure)
    return {"run_id": run_id, "reconstructed": reconstructed, "findings": len(findings),
            "passages": resolved["passages"], "unplaced_quotations": resolved["unplaced"],
            "coverage": coverage_summary(coverage(state, structure)), "gaps": sorted(set(gaps))}


def backfill(state: dict[str, Any], directory: Path) -> dict[str, Any]:
    """Give a saved paper its corpus, from what was actually kept. Idempotent.

    The document's identity, its canonical text and every character offset are
    recoverable, because the PDF and the quotations are still there. The run's
    model, prompt version, conversion and section choice are recoverable from
    the saved `extraction` record. Its run id, its timestamps and its exact
    prompt are not: the run id is reconstructed and marked as such, and the rest
    is absent and listed in `gaps`.
    """
    directory = Path(directory)
    block = ensure(state, directory)
    document = block.get("document") or {}
    report: dict[str, Any] = {"paper_id": state.get("id"), "filename": state.get("filename"),
                              "doc_id": document.get("doc_id"), "text_id": document.get("text_id")}
    registered = register_extraction(state, directory, reconstructed=True)
    report.update(registered)
    report["gaps"] = sorted(set(list(document.get("gaps") or []) + list(registered["gaps"])))
    if registered["coverage"] is None:
        report["error"] = "no converted text; nothing to resolve offsets against"
    return report
