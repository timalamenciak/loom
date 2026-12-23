"""The review workflow, without a web framework.

Everything the annotation interface does - upload, convert, generate, review,
annotate, accept, correct, judge, export - lives here as methods of
`ReviewService`. `web_app.py` is a thin Flask layer over it, and a second host
(Loom) can be another: it supplies a `paper_store.PaperStore`, a way to run a
job (`submit`), and the name of the person acting (`by=`), and maps
`ServiceError` onto its own responses. Nothing here imports Flask.

Two kinds of method:

- **Requests** (`upload`, `update`, `start`, `review_annotation`, ...) check
  what they are asked, change the saved state and return the paper as the
  browser sees it, or raise `ServiceError(status, message)` with the HTTP
  status the local server has always answered with.
- **Jobs** (`work`) run the model calls. `start` marks the paper busy and
  calls `submit(identifier, step, profile)`; the host runs
  `service.work(identifier, step, profile)` whenever and wherever it likes -
  a thread in the local server, a worker process in Loom. A job never raises:
  a failure is saved on the paper.
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from apps.interstitial.engine import (
    corpus,
    corpus_align,
    corpus_cnl,
    corpus_cnl_generate,
    corpus_export,
    corpus_parse,
    corpus_text,
    review_state,
    source_lookup,
    warp_design,
    warp_extract,
    warp_judge,
)
from apps.interstitial.engine.paper_store import PaperNotFound, now
from apps.interstitial.engine.pipeline import (
    CONVERSIONS,
    DEFAULT_CONVERSION,
    make_caller,
)

# What `defaults.judge` (or a paper's judge selection) says when no second
# model should look at the work. A model key is never this word.
NO_JUDGE = "none"
# Parts of the pipeline a host may switch off per paper: the second model's
# judgement and the controlled sentences. Both are evidence beside the work,
# never inputs to it, so a paper is complete without them.
OPTIONAL_PARTS = ("judge", "cnl")
STEPS = ("convert", "extract", "design", "annotate", "assemble", "align", "judge")
# A split makes at most this many sentences (f7a ... f7z).
SPLIT_LIMIT = 26
# What a sentence made by splitting keeps from the one it came from: its
# quotation, the passages it was located at, and what the extraction said
# about it. Not the model's reading (`triple`), alignments, parses or a fit:
# those describe the old wording.
SPLIT_INHERITS = ("source_span", "source_spans", "kind", "topics", "attribution", "cited_source",
                  "hedging", "run_id", "passage_ids", "unresolved_spans", "original_sentence")
DEFAULT_REVIEWER = "local reviewer"
CHANGED = "This document changed in another tab. Reload before editing."
BUSY = "Wait for the current job to finish."


class ServiceError(Exception):
    """A request the service refuses, with the HTTP status that says why.

    `message` is None where the local server has always answered with the
    status's own wording (an unknown paper or sentence).
    """

    def __init__(self, status: int, message: str | None = None):
        super().__init__(message or str(status))
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Download:
    data: bytes
    mimetype: str
    filename: str


def load_models(path):
    config = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    models = config.get("models", {})
    if not models or not all(isinstance(p, dict) and p.get("model") for p in models.values()):
        raise ValueError("Model YAML must contain a nonempty models mapping with model names.")
    for profile in models.values():
        backend = profile.get("backend", "ollama")
        if backend not in ("ollama", "openai", "anthropic"):
            raise ValueError(f"Unknown backend: {backend}")
        if backend != "anthropic" and not profile.get("base_url"):
            raise ValueError("Ollama/OpenAI model profiles need base_url.")
    for step in ("extract", "annotate"):
        if config.get("defaults", {}).get(step) not in models:
            raise ValueError(f"defaults.{step} must name a configured model.")
    # The judge is optional: absent or `none` means nothing is judged. Anything
    # else has to name a profile, so a typo turns judging off loudly rather
    # than quietly.
    judge = config.get("defaults", {}).get("judge", NO_JUDGE)
    if judge not in models and judge != NO_JUDGE:
        raise ValueError(f"defaults.judge must name a configured model or {NO_JUDGE!r}.")
    config.setdefault("defaults", {})["judge"] = judge
    return config


def current_annotation(finding, state=None, context=None):
    """Whether a finding's annotation may be exported: review_state decides."""
    return review_state.freshness(state or {}, finding, context)["exportable"]


def reply(state, context=None):
    """A paper as the browser sees it: with the server's freshness on every
    finding, and a split suggestion (warp_extract.suggest_split) on each one
    still under review, computed from its current wording and never stored."""
    shown = review_state.with_freshness(state, context)
    for finding in shown.get("findings") or []:
        live = finding.get("review") != "ignored" and not finding.get("split_into")
        finding["split_suggestion"] = (warp_extract.suggest_split(finding.get("sentence", ""))
                                       if live else None)
    return shown


def selected_sections(state):
    """The section indices to synthesize, or None when there is no choice to make.

    None means the whole article, which is what a document converted before the
    section choice existed has to be given: its `sections` were never recorded,
    so there is nothing to honour and nothing to narrow.
    """
    sections = state.get("sections")
    if not sections:
        return None
    return [entry["index"] for entry in sections if entry["include"]]


def finding_or_404(state, finding_id):
    finding = next((f for f in state["findings"] if f["finding_id"] == finding_id), None)
    if finding is None:
        raise ServiceError(404)
    return finding


class ReviewService:
    """`warp` (a warp_pipeline.WarpPipeline) is the default WARP release: new
    papers are made against it unless `upload` names another. A paper keeps the
    release it was made against; `warp_for(commit)` returns that release's
    pipeline (or None when it cannot be loaded). Without `warp_for` every paper
    uses `warp` (one release: the command line, tests). Without a release papers
    stay readable but nothing new can be uploaded, converted, annotated or
    assembled. `caller_factory(profile, step)`, `gateway_factory(directory)` and
    `parser_factory()` replace the model caller, the terminology gateway and
    the dependency parser (tests). `reviewer` is the name recorded when a
    request gives no `by=`. `switches(identifier)` returns which of
    OPTIONAL_PARTS are on for a paper (a part it leaves out is on); without
    it every part is on."""

    # A host hook (Loom: apps.ecoskos.export.for_interstitial): state ->
    # what a StatementSet export does with term gaps and prototype terms.
    export_terms: Any = None
    # A host hook (Loom: apps.ecoskos.picker): (concept, target, prefixes) ->
    # extra local candidates offered during automated grounding.
    extra_search: Any = None

    def __init__(self, *, config, store, engine, submit, warp=None, warp_for=None,
                 caller_factory=None, gateway_factory=None, parser_factory=None,
                 reviewer=None, logger=None, switches=None) -> None:
        self.config = config
        # Rereads `config` before each use when set (Loom's model endpoints).
        self.config_source: Callable[[], Any] | None = None
        self.store = store
        self.engine = engine
        self.submit = submit
        self.warp = warp
        self.warp_for = warp_for
        self.caller_for = caller_factory or make_caller
        self.gateway_factory = gateway_factory
        # The dependency parser, injectable like the model caller and the
        # terminology gateway, so the offline tests use the fixture parser and
        # never load a real pipeline.
        self.parser_for = parser_factory or corpus_parse.make_parser
        self.reviewer = reviewer
        self.log = logger or logging.getLogger("interstitial.review")
        self.switches = switches

    # -- helpers -----------------------------------------------------------

    def who(self, by=None):
        return by or self.reviewer or DEFAULT_REVIEWER

    def read(self, identifier):
        try:
            return self.store.read(identifier)
        except PaperNotFound:
            raise ServiceError(404)
        except ValueError as exc:  # a CAMO-era paper, or a format this build does not read
            raise ServiceError(410, str(exc))

    def directory(self, identifier):
        try:
            return self.store.directory(identifier)
        except PaperNotFound:
            raise ServiceError(404)

    def switched_on(self, identifier, part):
        """Whether an optional part of the pipeline runs for this paper."""
        if part not in OPTIONAL_PARTS:
            raise ValueError(f"not an optional part: {part}")
        return bool((self.switches(identifier) if self.switches else {}).get(part, True))

    def release(self, commit=None):
        """The WARP pipeline for `commit`; the default release without one."""
        if commit is None or self.warp_for is None:
            return self.warp
        if self.warp is not None and self.warp.provenance()["commit"] == commit:
            return self.warp
        return self.warp_for(commit)

    def warp_of(self, state):
        """The release a paper was made against."""
        dependency = (state.get("schema") or {}).get("dependency") or {}
        return self.release(dependency.get("commit"))

    def group_names(self, warp):
        return {g.name for g in warp.schema.groups} if warp is not None else set()

    def profile_of(self, state, step="annotate"):
        key = (state.get("models") or {}).get(step)
        models = self.config["models"]
        return copy.deepcopy(models.get(key)) if key in models else None

    def judge_prompts(self, warp=None):
        """The judging prompts: the WARP pipeline's, so there is one copy, and
        the file's own when no WARP release is loaded."""
        warp = warp if warp is not None else self.warp
        return warp.judge_prompts if warp is not None else warp_judge.load_prompts()

    def judge_profile_of(self, state):
        """The paper's judge model, or None when nothing should judge its work.

        A paper saved before judging existed has no selection, so it falls back
        to the configured default: an old paper picks up a judge the next time
        it is extracted or annotated, rather than being silently exempt.
        """
        key = (state.get("models") or {}).get("judge", self.config["defaults"].get("judge"))
        if key in (None, NO_JUDGE):
            return None
        return copy.deepcopy(self.config["models"].get(key))

    def context_of(self, state):
        warp = self.warp_of(state)
        if warp is not None:
            return warp.context(state, self.profile_of(state))
        return None

    def show(self, state):
        return reply(state, self.context_of(state))

    def editable_state(self, identifier, body):
        """A paper a person may change now: no job running, and the version they saw."""
        state = self.read(identifier)
        if state["busy"]:
            raise ServiceError(409, BUSY)
        if body.get("version") != state["version"]:
            raise ServiceError(409, CHANGED)
        return state

    # -- requests ------------------------------------------------------------

    def settings(self, commit=None):
        """The page's configuration, for the release `commit` (default: the
        default release): its groups and scopes are that release's."""
        warp, config = self.release(commit), self.config
        return dict(
            models={key: p.get("label", p["model"]) for key, p in config["models"].items()},
            defaults=config["defaults"],
            conversions=CONVERSIONS, default_conversion=DEFAULT_CONVERSION,
            corpus={"format": corpus.CORPUS_FORMAT, "text": corpus_text.TEXT_VERSION,
                    "export": corpus_export.EXPORT_FORMAT,
                    "coverage_statuses": list(corpus.COVERAGE_STATUSES),
                    "settable_coverage": list(corpus.SETTABLE_COVERAGE),
                    "alignment": corpus_align.ALIGNMENT_FORMAT,
                    "parse": corpus_parse.PARSE_VERSION,
                    "cnl": corpus_cnl.CNL_FORMAT,
                    "cnl_grammar": corpus_cnl.GRAMMAR_VERSION,
                    "alignment_roles": corpus_align.ROLES,
                    "alignment_operations": {
                        name: entry["evidence"]
                        for name, entry in corpus_align.OPERATIONS.items()}},
            judge={"version": warp_judge.JUDGE_VERSION,
                   "prompt_version": self.judge_prompts(warp).version,
                   "format": warp_judge.JUDGEMENT_FORMAT, "off": NO_JUDGE,
                   "default": config["defaults"].get("judge", NO_JUDGE),
                   "verdicts": list(warp_judge.VERDICTS),
                   "severities": list(warp_judge.SEVERITIES),
                   "extraction_criteria": warp_judge.EXTRACTION_CRITERIA,
                   "annotation_criteria": warp_judge.ANNOTATION_CRITERIA},
            warp=warp.provenance() if warp is not None else None,
            groups=[g.name for g in warp.schema.groups] if warp is not None else [],
            # Which fragment list holds which group's statements (the schema's
            # registry; the page never derives a group from a list's name).
            group_slots=({g.statements_slot: g.name for g in warp.schema.groups}
                         if warp is not None else {}),
            scopes=(list(warp.schema.enum_values("SemanticUnitScopeEnum"))
                    if warp is not None else []))

    def documents(self):
        return self.store.summaries()

    def require_schema(self, warp):
        """Refuse new papers when there is nothing to annotate them against."""
        if warp is None:
            raise ServiceError(503, "This WARP release is not loaded. Run `python manage.py "
                                    "warp acquire` for it, then restart.")

    def upload(self, filename, content, *, commit=None):
        """A new paper from a PDF's bytes, made against the release `commit`
        (default: the default release). `filename` must already be safe to use."""
        warp, store = self.release(commit), self.store
        self.require_schema(warp)
        if not content.startswith(b"%PDF-"):
            raise ServiceError(400, "This file does not have a PDF header.")
        identifier = store.new_identifier()
        directory = store.create(identifier)
        (directory / "article.pdf").write_bytes(content)
        filename = filename or "article.pdf"
        # Papers are WARP papers, against the release they were made with.
        state = review_state.new_state(identifier, filename,
                                       schema={"kind": "warp", "dependency": warp.provenance()},
                                       models=self.config["defaults"],
                                       conversion=DEFAULT_CONVERSION)
        state.update(busy=False, message="Choose a predicate group, then convert the PDF.")
        with store.lock:
            store.save(state)
        return self.show(state)

    def document(self, identifier):
        with self.store.lock:
            state = self.read(identifier)
            return self.show(state)

    def update(self, identifier, body, *, by=None):
        """Sentence edits and review decisions, and the paper's settings."""
        body = body or {}
        config, store = self.config, self.store
        with store.lock:
            state = self.editable_state(identifier, body)
            warp = self.warp_of(state)
            by_id = {f["finding_id"]: f for f in state["findings"]}
            for edit in body.get("findings", []):
                if edit.get("finding_id") not in by_id:
                    raise ServiceError(400, "Unknown sentence.")
                finding = by_id[edit["finding_id"]]
                sentence = edit.get("sentence", finding["sentence"])
                decision = edit.get("review", finding["review"])
                if finding.get("split_into") and (sentence != finding["sentence"]
                                                  or decision != finding["review"]):
                    raise ServiceError(409, f"{finding['finding_id']} was split into "
                                            f"{', '.join(finding['split_into'])}; review those "
                                            "sentences instead.")
                if not isinstance(sentence, str) or not sentence.strip() or len(sentence) > 30000:
                    raise ServiceError(400, "Sentences must contain between 1 and 30,000 characters.")
                if decision not in ("pending", "verified", "ignored"):
                    raise ServiceError(400, "Unknown review decision.")
                # Every change is appended to the finding's own history: an
                # earlier wording and who replaced it are evidence about the
                # extraction, so neither is overwritten. The reviewer is not
                # asked for anything extra - the edit itself is the record.
                who = self.who(by)
                if sentence != finding["sentence"]:
                    before = finding["sentence"]
                    finding.update(sentence=sentence, revision=finding["revision"] + 1,
                                   review="pending")
                    corpus.log_revision(finding, action="corrected", agent="human", by=who,
                                        before=before, after=sentence, status="corrected")
                elif decision != finding["review"]:
                    finding["review"] = decision
                    corpus.log_revision(
                        finding, agent="human", by=who,
                        action={"verified": "verified", "ignored": "ignored",
                                "pending": "reset"}[decision],
                        status=corpus.sentence_review_status(decision))
            if "conversion" in body:
                if "extraction" in state:
                    raise ServiceError(409, "Sentences already exist. The conversion they were "
                                            "made from cannot change.")
                if body["conversion"] not in CONVERSIONS:
                    raise ServiceError(400, "Unknown conversion.")
                state["conversion"] = body["conversion"]
            if "sections" in body:
                if not state.get("sections"):
                    raise ServiceError(400, "This document has no section list. "
                                            "Convert the PDF first.")
                if "extraction" in state:
                    raise ServiceError(409, "Sentences already exist. The sections they were "
                                            "made from cannot change.")
                chosen = body["sections"]
                if (not isinstance(chosen, list) or not all(
                        isinstance(index, int) and not isinstance(index, bool)
                        for index in chosen)):
                    raise ServiceError(400, "The section choice must be a list of section "
                                            "indices.")
                known = {entry["index"] for entry in state["sections"]}
                if not set(chosen) <= known:
                    raise ServiceError(400, "Unknown section.")
                # An empty choice saves: it is a half-finished edit, not a job.
                # Starting extraction with nothing chosen is what gets refused.
                for entry in state["sections"]:
                    entry["include"] = entry["index"] in set(chosen)
            if "predicate_group" in body:
                if warp is None:
                    raise ServiceError(503, "WARP is not loaded.")
                if state.get("predicate_group_locked") or "extraction" in state \
                        or state["findings"]:
                    raise ServiceError(409, "The predicate group is fixed once sentence "
                                            "generation starts. Upload the PDF again to choose "
                                            "another group.")
                group = body["predicate_group"]
                if not isinstance(group, str) or group not in self.group_names(warp):
                    raise ServiceError(400, "Choose a valid predicate group.")
                state["predicate_group"] = group
            if "choices" in body:
                raise ServiceError(400, "Choose the paper's predicate group before generating "
                                        "sentences; per-sentence group changes are no longer "
                                        "supported.")
            for step, key in body.get("models", {}).items():
                if step not in ("extract", "annotate", "judge"):
                    raise ServiceError(400, "Unknown model selection.")
                # Only the judge may be switched off: extraction and annotation
                # have no work to do without a model.
                if key not in config["models"] and not (step == "judge" and key == NO_JUDGE):
                    raise ServiceError(400, "Unknown model selection.")
                state["models"][step] = key
            state["version"] += 1
            store.save(state)
            return self.show(state)

    def editable_annotation(self, identifier, finding_id, body):
        state = self.read(identifier)
        if self.warp_of(state) is None:
            raise ServiceError(503, "WARP is not loaded.")
        if state["busy"]:
            raise ServiceError(409, BUSY)
        if body.get("version") != state["version"]:
            raise ServiceError(409, CHANGED)
        finding = finding_or_404(state, finding_id)
        envelope = finding.get("annotation")
        if not isinstance(envelope, dict) or envelope.get("format") != review_state.ANNOTATION_FORMAT \
                or envelope.get("error"):
            raise ServiceError(400, "This sentence has no WARP annotation to review.")
        return state, finding

    def review_annotation(self, identifier, finding_id, body, *, by=None):
        body = body or {}
        decision = body.get("decision")
        if decision not in ("accepted", "rejected", "pending"):
            raise ServiceError(400, "Unknown review decision.")
        with self.store.lock:
            state, finding = self.editable_annotation(identifier, finding_id, body)
            if decision == "accepted":
                status = review_state.freshness(state, finding, self.context_of(state))
                if status["status"] not in ("current", "needs_review", "accepted"):
                    raise ServiceError(409, "Only a current, valid annotation can be accepted: "
                                       + "; ".join(status["reasons"]))
            self.warp_of(state).review(finding, by=self.who(by), decision=decision)
            state["version"] += 1
            if state.get("assembly"):
                state["assembly"]["stale"] = True
            self.store.save(state)
            return self.show(state)

    def correct_annotation(self, identifier, finding_id, body, *, by=None, selected=None):
        """`selected`: terms the host verified were chosen from a lookup (never
        taken from the request body)."""
        body = body or {}
        with self.store.lock:
            state, finding = self.editable_annotation(identifier, finding_id, body)
            try:
                self.warp_of(state).correct(state, finding, by=self.who(by),
                                  corrections=body.get("corrections") or [],
                                  records=body.get("records"), note=str(body.get("note") or ""),
                                  chosen_terms=selected or ())
            except ValueError as exc:
                raise ServiceError(400, str(exc))
            state["version"] += 1
            if state.get("assembly"):
                state["assembly"]["stale"] = True
            self.store.save(state)
            return self.show(state)

    def split_finding(self, identifier, finding_id, body, *, by=None):
        """Replace one sentence by several, each a sentence of its own to review.

        The person sends the parts (`sentences`), edited or as the page
        suggested them; `suggested` names the rule of a suggestion they took
        unchanged, so the record says whether code or a person worded them.
        Each part gets the id of the parent plus a letter (f7a, f7b), inherits
        its quotation and passages, starts pending and records the split. The
        parent is set aside (ignored) with `split_into`, and keeps its own
        history; it can no longer be verified or edited.
        """
        body = body or {}
        parts = body.get("sentences")
        if (not isinstance(parts, list) or not 2 <= len(parts) <= SPLIT_LIMIT
                or not all(isinstance(p, str) and p.strip() and len(p) <= 30000 for p in parts)):
            raise ServiceError(400, f"A split needs between 2 and {SPLIT_LIMIT} sentences, each "
                                    "between 1 and 30,000 characters.")
        parts = [" ".join(p.split()) for p in parts]
        if len(set(parts)) != len(parts):
            raise ServiceError(400, "Two of the sentences are the same.")
        suggested = body.get("suggested")
        if suggested is not None and suggested != warp_extract.SPLIT_RULE:
            raise ServiceError(400, "Unknown split rule.")
        with self.store.lock:
            state = self.editable_state(identifier, body)
            parent = finding_or_404(state, finding_id)
            if parent.get("split_into"):
                raise ServiceError(409, f"{finding_id} was already split into "
                                        f"{', '.join(parent['split_into'])}.")
            if suggested and parts != (warp_extract.suggest_split(parent["sentence"]) or {}).get(
                    "sentences"):
                suggested = None  # edited after it was suggested: a person's wording
            taken = {f["finding_id"] for f in state["findings"]}
            letters = (chr(code) for code in range(ord("a"), ord("z") + 1))
            ids = []
            for letter in letters:
                if f"{finding_id}{letter}" not in taken:
                    ids.append(f"{finding_id}{letter}")
                if len(ids) == len(parts):
                    break
            if len(ids) < len(parts):
                raise ServiceError(409, "This sentence cannot be split into that many parts.")
            who = self.who(by)
            note = f"split from {finding_id}" + (f" as suggested by {suggested}" if suggested else "")
            children = []
            for new_id, text in zip(ids, parts):
                child = {key: copy.deepcopy(parent[key]) for key in SPLIT_INHERITS if key in parent}
                checks = {key: value for key, value in (parent.get("checks") or {}).items()
                          if key not in ("flags", "near_duplicate_of", "near_duplicate_ratio")}
                checks["flags"] = []
                child.update(finding_id=new_id, sentence=text, split_from=finding_id,
                             review="pending", revision=parent.get("revision", 0) + 1,
                             annotation=None, alignments=None, cnl=None, revisions=[],
                             checks=checks)
                corpus.log_revision(child, action="split", agent="human", by=who,
                                    before=parent["sentence"], after=text, status="corrected",
                                    note=note)
                children.append(child)
            parent.update(review="ignored", split_into=ids)
            corpus.log_revision(parent, action="split", agent="human", by=who,
                                status="corrected", note="split into " + ", ".join(ids)
                                + (f" as suggested by {suggested}" if suggested else ""))
            at = state["findings"].index(parent) + 1
            state["findings"][at:at] = children
            state["version"] += 1
            if state.get("assembly"):
                state["assembly"]["stale"] = True
            self.store.save(state)
            return self.show(state)

    def seed_source(self, identifier, record, *, source="ris"):
        """Seed a newly created paper's source_document from inherited metadata
        (e.g. an imported RIS record) before conversion runs."""
        seeded = source_lookup.from_document(record or {}, source=source)
        if not seeded["record"]:
            return None
        with self.store.lock:
            state = self.read(identifier)
            state["source_document"] = seeded
            cit = source_lookup.citation(seeded["record"])
            if cit:
                state["citation"] = cit
            state["version"] = state.get("version", 0) + 1
            self.store.save(state)
            return self.show(state)

    def sync_source(
        self,
        identifier,
        record,
        *,
        source="document",
        by=None,
        overwrite=True,
        clear_missing=False,
        matched_on=None,
    ):
        """Sync bibliographic metadata from the host Document into an existing
        paper's source_document.

        Returns the updated paper state when at least one field changed, or
        None when the paper is busy or already matches. When `overwrite` is
        False, verified records are untouched and only blank fields are filled.
        """
        who = self.who(by)
        normalized = source_lookup.from_document(record or {}, source=source)["record"]
        with self.store.lock:
            state = self.read(identifier)
            if state.get("busy"):
                return None
            existing = state.get("source_document")
            if not overwrite and isinstance(existing, dict) and existing.get("review") == "verified":
                return None
            current = copy.deepcopy(existing or source_lookup.from_document({}, source=source))
            cur_record = dict(current.get("record") or {})
            provenance = dict(current.get("provenance") or {})
            before = copy.deepcopy(cur_record)
            changes = {}
            for key in source_lookup.EDITABLE:
                if key in normalized:
                    new_val = normalized[key]
                    old_val = cur_record.get(key)
                    if not overwrite and old_val not in (None, "", []):
                        continue
                    if new_val != old_val:
                        changes[key] = {"from": old_val, "to": new_val}
                        cur_record[key] = new_val
                        provenance[key] = {"source": source, "by": who, "at": now()}
                elif overwrite and clear_missing and key in (record or {}):
                    old_val = cur_record.get(key)
                    if old_val not in (None, "", []):
                        changes[key] = {"from": old_val, "to": None}
                        cur_record.pop(key, None)
                        provenance.pop(key, None)
            if not changes:
                return None
            if cur_record.get("doi"):
                cur_record["document_id"] = cur_record["doi"]
                provenance["document_id"] = provenance.get("doi", {"source": source})
            else:
                cur_record.pop("document_id", None)
                provenance.pop("document_id", None)
            current.setdefault("history", []).append(
                {
                    "at": now(),
                    "by": who,
                    "action": "document_sync",
                    "source": source,
                    "before": before,
                    "changes": changes,
                }
            )
            if overwrite:
                current["review"] = "pending"
                current.pop("verified_by", None)
                current.pop("verified_at", None)
            if matched_on:
                crossref = dict(current.get("crossref") or {"matched_on": None, "record": {}, "retrievals": []})
                crossref["matched_on"] = matched_on
                current["crossref"] = crossref
            current["record"] = cur_record
            current["provenance"] = provenance
            state["source_document"] = current
            cit = source_lookup.citation(cur_record)
            if cit:
                state["citation"] = cit
            if state.get("assembly"):
                state["assembly"]["stale"] = True
            state["version"] = state.get("version", 0) + 1
            self.store.save(state)
            return self.show(state)

    def update_source(self, identifier, body, *, by=None):
        """Edit one or more bibliographic fields on source_document."""
        body = body or {}
        who = self.who(by)
        with self.store.lock:
            state = self.editable_state(identifier, body)
            current = copy.deepcopy(state.get("source_document") or source_lookup.from_document({}, source="human"))
            record = dict(current.get("record") or {})
            provenance = dict(current.get("provenance") or {})
            before = copy.deepcopy(record)
            changes = {}
            for key in source_lookup.EDITABLE:
                if key not in body:
                    continue
                val = body[key]
                if val in (None, "", []):
                    new_val = None
                elif key == "authors":
                    if isinstance(val, str):
                        items = [part.strip() for part in val.replace("\r", "\n").split("\n") if part.strip()]
                    elif isinstance(val, list):
                        items = [str(part).strip() for part in val if str(part).strip()]
                    else:
                        raise ServiceError(400, "Authors must be a list of names.")
                    new_val = items or None
                elif key == "year":
                    try:
                        yr = int(str(val).strip())
                    except (TypeError, ValueError):
                        raise ServiceError(400, "Year must be a 4-digit integer.")
                    if not (1400 <= yr <= 2100):
                        raise ServiceError(400, "Year must be between 1400 and 2100.")
                    new_val = yr
                elif key == "doi":
                    try:
                        new_val = source_lookup.normalize_doi(str(val))
                    except ValueError as exc:
                        raise ServiceError(400, str(exc))
                else:
                    text = str(val).strip()
                    if len(text) > 2000:
                        raise ServiceError(400, f"{key} is too long.")
                    new_val = text or None
                old_val = record.get(key)
                if new_val != old_val:
                    changes[key] = {"from": old_val, "to": new_val}
                    if new_val is None:
                        record.pop(key, None)
                        provenance.pop(key, None)
                    else:
                        record[key] = new_val
                        provenance[key] = {"source": "human", "by": who, "at": now()}
            if record.get("doi"):
                record["document_id"] = record["doi"]
                provenance["document_id"] = provenance.get("doi", {"source": "human"})
            else:
                record.pop("document_id", None)
                provenance.pop("document_id", None)
            if changes:
                current.setdefault("history", []).append(
                    {"at": now(), "by": who, "action": "edited", "before": before, "changes": changes}
                )
                current["review"] = "pending"
                current.pop("verified_by", None)
                current.pop("verified_at", None)
                if state.get("assembly"):
                    state["assembly"]["stale"] = True
            current["record"] = record
            current["provenance"] = provenance
            state["source_document"] = current
            cit = source_lookup.citation(record)
            if cit:
                state["citation"] = cit
            state["version"] += 1
            self.store.save(state)
            return self.show(state)

    def lookup_source_doi(self, identifier, body, *, by=None):
        """Pull bibliographic fields from Crossref for a user-supplied DOI."""
        body = body or {}
        raw_doi = body.get("doi")
        if not raw_doi or not str(raw_doi).strip():
            raise ServiceError(400, "Enter a DOI to look up in Crossref.")
        try:
            source_lookup.normalize_doi(str(raw_doi))
        except ValueError as exc:
            raise ServiceError(400, str(exc))
        who = self.who(by)
        with self.store.lock:
            state = self.editable_state(identifier, body)
            directory = self.directory(identifier)
            existing = copy.deepcopy(state.get("source_document") or {})
        looked = source_lookup.lookup_by_doi(directory, str(raw_doi), existing=existing)
        with self.store.lock:
            state = self.editable_state(identifier, body)
            current = copy.deepcopy(state.get("source_document") or source_lookup.from_document({}, source="human"))
            before = copy.deepcopy(current.get("record") or {})
            if not looked.get("found"):
                # Keep user's DOI as warning feedback without overwriting existing clean fields.
                current["warnings"] = list(looked.get("warnings") or [])
                state["source_document"] = current
                state["version"] += 1
                self.store.save(state)
                return {**self.show(state), "crossref_found": False, "crossref_warnings": current["warnings"]}
            history = list(current.get("history") or [])
            history.append(
                {
                    "at": now(),
                    "by": who,
                    "action": "crossref_doi",
                    "doi": looked["doi"],
                    "before": before,
                }
            )
            current.update(
                version=looked["version"],
                record=looked["record"],
                provenance=looked["provenance"],
                article=looked["article"],
                crossref=looked["crossref"],
                warnings=looked["warnings"],
                review="pending",
                history=history,
            )
            current.pop("verified_by", None)
            current.pop("verified_at", None)
            state["source_document"] = current
            cit = source_lookup.citation(current["record"])
            if cit:
                state["citation"] = cit
            if state.get("assembly"):
                state["assembly"]["stale"] = True
            state["version"] += 1
            self.store.save(state)
            return {**self.show(state), "crossref_found": True, "crossref_warnings": current["warnings"]}

    def verify_source(self, identifier, body, *, by=None):
        """Mark source_document as human-verified (or reset to pending)."""
        body = body or {}
        decision = body.get("review", "verified")
        if decision not in ("verified", "pending"):
            raise ServiceError(400, "Unknown source verification decision.")
        who = self.who(by)
        with self.store.lock:
            state = self.editable_state(identifier, body)
            current = copy.deepcopy(state.get("source_document") or source_lookup.from_document({}, source="human"))
            if decision == "verified" and not (current.get("record") or {}).get("title"):
                raise ServiceError(400, "Enter at least a title before verifying the source document.")
            if current.get("review") != decision:
                current["review"] = decision
                if decision == "verified":
                    current["verified_by"] = who
                    current["verified_at"] = now()
                else:
                    current.pop("verified_by", None)
                    current.pop("verified_at", None)
                current.setdefault("history", []).append(
                    {"at": now(), "by": who, "action": decision}
                )
            state["source_document"] = current
            state["version"] += 1
            self.store.save(state)
            return self.show(state)

    def reanchor_finding(self, identifier, finding_id, body, *, by=None):
        """Update a finding's source_span quotation against the converted PDF
        text (fixing OCR/extraction quotation mismatches), recompute span_status,
        sync any existing annotation's spans/original_text, and revalidate."""
        body = body or {}
        text = " ".join(str(body.get("text") or "").split())
        if not text:
            raise ServiceError(400, "Provide the verbatim quotation from the article.")
        section = str(body.get("section") or "").strip()
        who = self.who(by)
        with self.store.lock:
            state = self.editable_state(identifier, body)
            finding = finding_or_404(state, finding_id)
            directory = self.directory(identifier)
            markdown = corpus.read_canonical(directory, state) or ""
            from apps.interstitial.engine import extract_findings as ef
            from apps.interstitial.engine import model_support as ms
            if markdown:
                doc_norm = ms.normalize(markdown)
                sentences = [ms.normalize(s) for s in ef.split_sentences(markdown)]
                status, ratio = ef.verify_span(text, doc_norm, sentences)
                resolved_sec = ef.section_of_span(text, markdown, ef.section_spans(markdown))
            else:
                status, ratio, resolved_sec = "exact", 1.0, section or None
            if status not in ("exact", "fuzzy"):
                raise ServiceError(
                    400,
                    "That quotation was not found in the converted article text. "
                    "Copy a continuous stretch directly from the paper.",
                )
            old_span = copy.deepcopy(finding.get("source_span") or {})
            new_sec = section or resolved_sec or old_span.get("section") or ""
            finding["source_span"] = {"text": text, "section": new_sec}
            checks = dict(finding.get("checks") or {})
            flags = [
                f for f in checks.get("flags") or []
                if f not in ("source_span_not_in_article", "source_span_inexact")
            ]
            if status == "fuzzy":
                flags.append("source_span_inexact")
            checks.update(
                span_status=status,
                span_match_ratio=ratio,
                section_resolved=resolved_sec or checks.get("section_resolved"),
                section=new_sec or checks.get("section"),
                flags=flags,
            )
            finding["checks"] = checks
            corpus.log_revision(
                finding,
                action="reanchored",
                agent="human",
                by=who,
                before=old_span,
                after=finding["source_span"],
            )
            warp = self.warp_of(state)
            envelope = finding.get("annotation")
            if warp is not None and isinstance(envelope, dict) and envelope.get("fragment"):
                fragment = copy.deepcopy(envelope["fragment"])
                records = fragment.get("records") or {}
                span_entry = {"text": text, **({"section": new_sec} if new_sec else {})}
                for group in warp.schema.groups:
                    for stmt in records.get(group.statements_slot) or []:
                        stmt["original_text"] = text
                        stmt["source_spans"] = [span_entry]
                # Keep inputs_hash synced to the re-anchored quotation so re-anchoring
                # repairs fidelity without forcing an LLM refit.
                context = self.context_of(state)
                if context is not None:
                    new_inputs = review_state.annotation_inputs(state, finding, context)
                    envelope["inputs"] = new_inputs
                    envelope["inputs_hash"] = review_state.digest(new_inputs)
                review_state.apply_manual_edit(
                    envelope, fragment, by=who, note="re-anchored source quotation"
                )
                warp.revalidate(state, finding, envelope)
            if state.get("assembly"):
                state["assembly"]["stale"] = True
            state["version"] += 1
            self.store.save(state)
            return self.show(state)

    def review_design(self, identifier, body, *, by=None):
        """Edit, leave out, verify or reset the study design record (warp_design.update)."""
        body = body or {}
        with self.store.lock:
            state = self.editable_state(identifier, body)
            if state.get("design") is None and (body.get("add_study") or body.get("studies")):
                state["design"] = warp_design.manual_container()
                if body.get("add_study") and not body.get("studies"):
                    body = {k: v for k, v in body.items() if k != "add_study"}
            try:
                warp_design.update(state.get("design"), body, by=self.who(by))
            except ValueError as exc:
                raise ServiceError(400, str(exc))
            if state.get("assembly"):
                state["assembly"]["stale"] = True
            state["version"] += 1
            self.store.save(state)
            return self.show(state)

    def coverage(self, identifier, wanted=None):
        """What became of every paragraph of the article: the corpus's negatives.

        Read-only and derived, so it costs nothing and needs nothing from the
        reviewer. `wanted` narrows it, which is how a reviewer finds the
        paragraphs a run read and said nothing about.
        """
        if wanted is not None and wanted not in corpus.COVERAGE_STATUSES:
            raise ServiceError(400, "Unknown coverage status.")
        with self.store.lock:
            state = self.read(identifier)
        structure = corpus.load_structure(self.directory(identifier), state)
        if structure is None:
            raise ServiceError(409, "Convert the PDF first: coverage is measured against the "
                                    "converted text.")
        rows = corpus.coverage(state, structure)
        chosen = [row for row in rows if wanted is None or row["status"] == wanted]
        return dict(summary=corpus.coverage_summary(rows),
                    statuses=list(corpus.COVERAGE_STATUSES),
                    settable=list(corpus.SETTABLE_COVERAGE),
                    coverage=[{**row, "text": structure["text"][row["start"]:row["end"]]}
                              for row in chosen])

    def confirm_coverage(self, identifier, body, *, by=None):
        """Record that a person read these paragraphs and found no finding in them.

        Optional, and the only human input the corpus asks for anywhere: a
        confirmed absence is a labelled negative, which a model's silence is
        not. `unreviewed` withdraws an earlier decision.
        """
        body = body or {}
        units = body.get("units")
        status = body.get("status")
        if not isinstance(units, list) or not units or not all(isinstance(u, str) for u in units):
            raise ServiceError(400, "Name the paragraphs to record, as a list of unit ids.")
        if status not in corpus.SETTABLE_COVERAGE:
            raise ServiceError(400, "A reviewer can record "
                               + ", ".join(corpus.SETTABLE_COVERAGE) + ".")
        with self.store.lock:
            state = self.editable_state(identifier, body)
            structure = corpus.load_structure(self.directory(identifier), state)
            if structure is None:
                raise ServiceError(409, "Convert the PDF first.")
            known = {paragraph["id"] for paragraph in structure["paragraphs"]}
            unknown = sorted(set(units) - known)
            if unknown:
                raise ServiceError(400, "Unknown paragraph: " + ", ".join(unknown[:3]))
            corpus.set_coverage(state, units, status, by=self.who(by),
                                agent="human", note=str(body.get("note") or ""))
            state["version"] += 1
            self.store.save(state)
            rows = corpus.coverage(state, structure)
            return dict(summary=corpus.coverage_summary(rows), version=state["version"])

    def alignments(self, identifier, finding_id):
        """One sentence's alignments as two texts and the spans to highlight.

        Read-only and computed, so inspecting costs nothing and changes
        nothing. The browser receives offsets relative to the text it is given,
        which is all a highlight needs.
        """
        with self.store.lock:
            state = self.read(identifier)
            finding = finding_or_404(state, finding_id)
        structure = corpus.load_structure(self.directory(identifier), state)
        if structure is None:
            raise ServiceError(409, "Convert the PDF first: alignments point into its converted "
                                    "text.")
        return corpus_align.display(state, finding, structure)

    def review_alignments(self, identifier, finding_id, body, *, by=None):
        """Accept or reject a sentence's proposed alignments. Optional, never required.

        The operations a model returns are proposals about its own work, so
        they are worth a person's verdict; nothing in the pipeline waits for
        one, and no alignment is ever built by hand here.
        """
        body = body or {}
        decision = body.get("decision")
        if decision not in ("accepted", "rejected", "pending"):
            raise ServiceError(400, "Unknown review decision.")
        with self.store.lock:
            state = self.editable_state(identifier, body)
            finding = finding_or_404(state, finding_id)
            if not isinstance(finding.get("alignments"), dict):
                raise ServiceError(400, "This sentence has no alignments to review.")
            status = corpus_align.staleness(finding)["status"]
            if decision == "accepted" and status in ("stale", "failed", "none"):
                raise ServiceError(409, f"These alignments are {status}; align the sentence "
                                        "again first.")
            corpus_align.review(finding, by=self.who(by), decision=decision)
            state["version"] += 1
            self.store.save(state)
            return self.show(state)

    def review_judgement(self, identifier, finding_id, body, *, by=None):
        """Accept or set aside a sentence's judgement. Optional, never required.

        A verdict is one model's reading of another's work, so it is worth a
        person's answer; nothing in the pipeline waits for one, and accepting a
        judgement neither verifies the sentence nor applies a suggested
        rewording. Changing the sentence is `update`, by hand.
        """
        body = body or {}
        decision = body.get("decision")
        if decision not in ("accepted", "rejected", "pending"):
            raise ServiceError(400, "Unknown review decision.")
        with self.store.lock:
            state = self.editable_state(identifier, body)
            finding = finding_or_404(state, finding_id)
            if not isinstance(finding.get("judgement"), dict):
                raise ServiceError(400, "This sentence has no judgement to review.")
            status = warp_judge.staleness(finding)["status"]
            if decision == "accepted" and status in ("stale", "failed", "none"):
                raise ServiceError(409, f"This judgement is {status}; judge the sentence again "
                                        "first.")
            warp_judge.review(finding, by=self.who(by), decision=decision)
            state["version"] += 1
            self.store.save(state)
            return self.show(state)

    def start(self, identifier, step, body):
        """Queue a job: check it may run, mark the paper busy, hand it to `submit`."""
        body = body or {}
        config, store = self.config, self.store
        if step not in STEPS:
            raise ServiceError(404)
        with store.lock:
            state = self.read(identifier)
            warp = self.warp_of(state)
            if state["busy"]:
                raise ServiceError(409, "A job is already running for this document.")
            if body.get("version") != state["version"]:
                raise ServiceError(409, "This document changed. Reload before starting a job.")
            if step in ("convert", "extract") and "extraction" in state:
                raise ServiceError(409, "Sentences already exist. Upload the PDF again for a "
                                        "fresh extraction.")
            if step == "convert":
                if not body.get("pass1_only") and (
                    warp is None or state.get("predicate_group") not in self.group_names(warp)
                ):
                    raise ServiceError(400, "Choose a predicate group before converting the PDF.")
            if step == "extract":
                # Converting inside extraction would quietly send the whole
                # article, so a document whose conversion failed is converted
                # again rather than extracted past a choice it never offered.
                if not state.get("sections"):
                    raise ServiceError(409, "Convert the PDF first.")
                if not selected_sections(state):
                    raise ServiceError(400, "Select at least one section to synthesize.")
                if warp is None or state.get("predicate_group") not in self.group_names(warp):
                    raise ServiceError(400, "Choose a predicate group before generating "
                                            "sentences.")
                state["predicate_group_locked"] = True
                if "include_cited" in body:
                    state["extract_include_cited"] = bool(body["include_cited"])
            if step == "design" and (state.get("corpus") or {}).get("document") is None:
                raise ServiceError(409, "Convert the PDF first: the study design is read from "
                                        "its converted text.")
            if step == "annotate" and not any(f["review"] == "verified" for f in state["findings"]):
                raise ServiceError(400, "Verify at least one sentence first.")
            if step == "align":
                # Alignments describe the extraction, so they need sentences and
                # the converted text, but not a verified or annotated one.
                if not state["findings"]:
                    raise ServiceError(400, "Generate sentences first.")
                if (state.get("corpus") or {}).get("document") is None:
                    raise ServiceError(409, "Convert the PDF first: alignments are measured "
                                            "against its converted text.")
            if step == "judge":
                # Judging reads the sentences and, where there are any, the
                # annotations. It needs neither a verified sentence nor a
                # converted text: it reads what the extraction quoted.
                if not state["findings"]:
                    raise ServiceError(400, "Generate sentences first.")
                if not self.switched_on(identifier, "judge"):
                    raise ServiceError(400, "LLM-as-a-judge is switched off for this paper.")
                chosen = (state.get("models") or {}).get("judge", config["defaults"].get("judge"))
                if chosen in (None, NO_JUDGE):
                    raise ServiceError(400, "Choose a judge model first.")
            if step in ("annotate", "assemble") and warp is None:
                raise ServiceError(503, "WARP is not loaded.")
            profile = None
            if step not in ("convert", "assemble", "judge"):
                # Alignment reads the article and the sentence, which is the
                # extraction model's job, not the annotation model's.
                model_key = state["models"]["extract" if step in ("align", "design") else step]
                if model_key not in config["models"]:
                    raise ServiceError(400, "Select an available model first.")
                profile = copy.deepcopy(config["models"][model_key])
            state.update(busy=True, error=None, message="Queued for " + step + ".")
            store.save(state)
            self.submit(identifier, step, profile)
            return self.show(state)

    # -- downloads -----------------------------------------------------------

    def download(self, identifier, variant="full", *, text=True, drafts=False, unresolved=False,
                 replacements=False):
        """The full record, `variant="schema"` for the schema records alone, or
        `variant="corpus"` for this paper's parallel corpus as JSONL.

        The full export carries the grounding lookups, the fit commentary and the
        call statistics, which run to megabytes on a whole paper. The schema
        variant keeps only the records and the sentence each came from, so the
        annotation can be read through by hand.
        """
        if variant not in ("full", "schema", "corpus"):
            raise ServiceError(400, "Unknown download variant.")
        with self.store.lock:
            state = self.read(identifier)
        if state["busy"]:
            raise ServiceError(409, "Wait for annotation to finish before downloading.")
        if variant == "corpus":
            # The parallel corpus for this one paper, as JSONL: the manifest on
            # the first line, then one record per line, each saying its type.
            # So does a paper with nothing
            # annotated yet: the prose, the sentences and the coverage are the
            # dataset whether or not a graph was fitted.
            if (state.get("corpus") or {}).get("document") is None:
                raise ServiceError(409, "Convert the PDF first: the corpus is built on its "
                                        "converted text.")
            data = corpus_export.dumps(
                [(state, self.directory(identifier))], include_text=text, with_drafts=drafts,
                note=f"one paper exported from the local annotation interface: {state['filename']}")
            return Download(data, "application/x-ndjson",
                            Path(state["filename"]).stem + corpus_export.STREAM_SUFFIX)
        return self.download_warp(state, variant, unresolved=unresolved, replacements=replacements)

    def download_warp(self, state, variant, *, unresolved=False, replacements=False):
        """`schema`: the WARP StatementSet of accepted annotations, validated as
        written, or 409 with every reason. `full`: the review bundle, always."""
        from apps.interstitial.engine import warp_export
        warp = self.warp_of(state)
        if warp is None:
            raise ServiceError(503, "WARP is not loaded.")
        statements_name, bundle_name = warp_export.filenames(state)
        workdir = self.directory(state["id"])
        try:
            # The host may say what becomes of term gaps and prototype terms
            # (Loom does: apps.ecoskos.export).
            hook = self.export_terms
            terms = hook(state, unresolved=unresolved, replacements=replacements) if hook else None
            data, export = warp_export.statement_export(warp, state, profile=self.profile_of(state),
                                                        reviewer=self.reviewer, workdir=workdir,
                                                        terms=terms)
            error = None
        except warp_export.ExportError as exc:
            data, export, error = None, None, exc
        if variant == "schema":
            if error is not None:
                raise ServiceError(409, str(error))
            return Download(data, "application/yaml", statements_name)
        bundle = warp_export.review_bundle(warp, state, profile=self.profile_of(state),
                                           reviewer=self.reviewer, export=export,
                                           export_error=str(error) if error else None)
        return Download(warp_export.dump(bundle), "application/yaml", bundle_name)

    # -- jobs ----------------------------------------------------------------

    def progress(self, identifier, message):
        with self.store.lock:
            state = self.store.read(identifier)
            state["message"] = message
            self.store.save(state)

    def reporter(self, identifier):
        return lambda message: self.progress(identifier, message)

    def build_corpus(self, identifier, directory, step):
        """Record the corpus for a step that has already been saved.

        The corpus is evidence about the work, not the work itself, so it is
        built after the expensive step is on disk and a failure here is reported
        rather than raised: a conversion or a paid extraction is never lost to
        it. `migrate_corpus.py apply` builds what a failure here left out.
        """
        store = self.store
        with store.lock:
            state = store.read(identifier)
            try:
                registered = (corpus.register_extraction(state, directory) if step == "extract"
                              else {"document": corpus.ensure(state, directory)["document"]})
                store.save(state)
                return registered
            except Exception as exc:
                self.log.exception("Recording the corpus after %s failed", step)
                return {"passages": 0, "unplaced_quotations": 0, "error": str(exc)}

    def align_sentences(self, identifier, directory, profile, *, refresh=False, findings=None):
        """Propose and check the semantic alignments of a paper's sentences.

        One line back for the job message. Each chunk is saved as it returns, so
        a failure late in a paper keeps the alignments already found; a failure
        of the whole step is reported and never raised, because alignments are
        evidence about an extraction that has already been paid for.
        """
        store = self.store
        caller = self.caller_for(profile, "extract") if profile else None
        if caller is None:
            return "No model is selected, so no alignment was proposed."
        try:
            with store.lock:
                state = store.read(identifier)
            report = corpus_align.run(
                caller, state, directory, findings=findings, refresh=refresh, model=profile,
                progress=self.reporter(identifier))
            with store.lock:
                saved = store.read(identifier)
                by_id = {f["finding_id"]: f for f in state.get("findings") or []}
                for finding in saved.get("findings") or []:
                    proposed = by_id.get(finding["finding_id"], {}).get("alignments")
                    # A sentence edited while the job ran keeps its own state:
                    # an alignment of the old wording would describe nothing.
                    if proposed is not None and \
                            proposed.get("sentence_sha256") == corpus_text.text_sha256(
                                finding.get("sentence") or ""):
                        finding["alignments"] = proposed
                # An alignment may cite a stretch the extraction never quoted,
                # which becomes a passage of the corpus. Merged rather than
                # assigned, so nothing else in the block can be lost here.
                found = corpus.ensure(saved)["passages"]
                for passage_id, passage in ((state.get("corpus") or {}).get("passages")
                                            or {}).items():
                    found.setdefault(passage_id, passage)
                store.save(saved)
        except Exception as exc:
            self.log.exception("Aligning %s failed", identifier)
            return f"Alignment failed: {exc}"
        if report.get("error"):
            return f"No alignment: {report['error']}"
        if not report["findings"]:
            return "Alignments are current."
        counts = report["by_status"]
        return (f"Aligned {report['aligned']} sentence(s): {report['alignments']} alignments "
                f"({counts['valid']} valid, {counts['unverified']} to check, "
                f"{counts['invalid']} invalid)"
                + (f"; {report['failed']} sentence(s) failed." if report["failed"] else "."))

    def judge_sentences(self, identifier, judge, *, refresh=False, findings=None):
        """A second model's assessment of the sentences this paper's extraction wrote.

        One line back for the job message. Never raises: a judgement is evidence
        about an extraction that has already been paid for, so a judge that
        fails costs its own calls and nothing else. Nothing in the pipeline acts
        on a verdict - it is written onto the findings for a reviewer to read.
        """
        store = self.store
        if not self.switched_on(identifier, "judge"):
            return "LLM-as-a-judge is switched off, so the sentences were not judged."
        if judge is None:
            return "No judge model is selected, so the sentences were not judged."
        try:
            with store.lock:
                state = store.read(identifier)
            warp = self.warp_of(state)
            # A judgement reads one sentence and its passage, not the article,
            # so the annotation token budget is the right one for it.
            report = warp_judge.run(self.caller_for(judge, "annotate"), state,
                                    findings=findings, refresh=refresh, judge_model=judge,
                                    schema=warp.schema if warp is not None else None,
                                    prompts=self.judge_prompts(warp),
                                    progress=self.reporter(identifier))
            with store.lock:
                saved = store.read(identifier)
                by_id = {f["finding_id"]: f for f in state.get("findings") or []}
                for finding in saved.get("findings") or []:
                    judged = by_id.get(finding["finding_id"], {}).get("judgement")
                    # A sentence edited while the job ran keeps its own state: a
                    # judgement of the old wording describes nothing.
                    wording = corpus_text.text_sha256(finding.get("sentence") or "")
                    if judged is not None and judged.get("sentence_sha256") == wording:
                        finding["judgement"] = judged
                saved["extraction_judgement"] = report
                store.save(saved)
        except Exception as exc:
            self.log.exception("Judging the sentences of %s failed", identifier)
            return f"The sentences were not judged: {exc}"
        return warp_judge.summary_line(report)

    def judge_annotations(self, identifier, judge, *, refresh=False, findings=None):
        """A second model's assessment of this paper's current annotations.

        Reported and never raised, for the same reason as the sentences: the
        fits are already paid for. A verdict accepts nothing and rejects
        nothing; acceptance stays a person's decision.
        """
        store = self.store
        if not self.switched_on(identifier, "judge"):
            return "LLM-as-a-judge is switched off, so the annotations were not judged."
        if judge is None:
            return "No judge model is selected, so the annotations were not judged."
        try:
            with store.lock:
                state = store.read(identifier)
            report = warp_judge.run_annotations(
                self.caller_for(judge, "annotate"), state, findings=findings, refresh=refresh,
                judge_model=judge, prompts=self.judge_prompts(self.warp_of(state)),
                progress=self.reporter(identifier))
            with store.lock:
                saved = store.read(identifier)
                by_id = {f["finding_id"]: f for f in state.get("findings") or []}
                for finding in saved.get("findings") or []:
                    judged = (by_id.get(finding["finding_id"], {}).get("annotation")
                              or {}).get("judgement")
                    annotation = finding.get("annotation")
                    # The judgement carries the fragment hash it was made from,
                    # so an annotation refitted or corrected while the job ran
                    # keeps its own: record_result's rule, across the save.
                    if judged and isinstance(annotation, dict) and \
                            judged.get("fragment_hash") == annotation.get("fragment_hash"):
                        annotation["judgement"] = judged
                saved["annotation_judgement"] = report
                store.save(saved)
        except Exception as exc:
            self.log.exception("Judging the annotations of %s failed", identifier)
            return f"The annotations were not judged: {exc}"
        return warp_judge.summary_line(report)

    def parse_sentences(self, identifier, directory, *, refresh=False):
        """Run the dependency parser over the article and its sentences.

        No model call and no network: this is a local parser, so it runs as part
        of the same job rather than as a step a reviewer has to remember. A
        missing parser is reported in one line and nothing else changes - the
        corpus is complete without it, and `warp_cli.py parse` can fill it in
        later.
        """
        store = self.store
        try:
            parser = self.parser_for()
            with store.lock:
                state = store.read(identifier)
            summary = corpus_parse.analyse_paper(
                parser, state, directory, refresh=refresh, progress=self.reporter(identifier))
            if summary.get("error"):
                return f"No linguistic analysis: {summary['error']}"
            with store.lock:
                saved = store.read(identifier)
                corpus.ensure(saved)["parse"] = summary
                store.save(saved)
            return (f"Parsed with {summary['provenance']['model_name']} "
                    f"{summary['provenance']['model_version']}: "
                    f"{summary['document']['tokens']} article tokens, "
                    f"{summary['sentences']['count']} sentence(s).")
        except corpus_parse.ParserUnavailable as exc:
            return f"No linguistic analysis: {exc}"
        except Exception as exc:
            self.log.exception("Parsing %s failed", identifier)
            return f"Linguistic analysis failed: {exc}"

    def write_controlled_sentences(self, identifier, directory, profile, *, refresh=False):
        """Write each sentence's controlled form, and parse it on the way in.

        The third representation (CNL.md), generated beside the second and never
        over it. The model writes a candidate; the grammar decides whether it is
        a controlled sentence, so the line this returns is a count of what
        parsed, not of what was produced.
        """
        if not self.switched_on(identifier, "cnl"):
            return "Controlled sentences are switched off, so none was written."
        store = self.store
        caller = self.caller_for(profile, "extract") if profile else None
        if caller is None:
            return "No model is selected, so no controlled sentence was written."
        with store.lock:
            state = store.read(identifier)
        if (state.get("corpus") or {}).get("document") is None:
            # The export's sentence ids come from the corpus, so a controlled
            # sentence written for a paper with no corpus document could not be
            # exported with the other two representations. The model calls are
            # not spent on it.
            return ("No controlled sentences: this paper has no corpus document, so a "
                    "controlled sentence could not be exported with it.")
        try:
            report = corpus_cnl_generate.run(
                caller, state, refresh=refresh, model=profile, progress=self.reporter(identifier))
            if report.get("error"):
                return f"No controlled sentences: {report['error']}"
            with store.lock:
                saved = store.read(identifier)
                written = {finding["finding_id"]: finding.get("cnl")
                           for finding in state.get("findings") or []}
                for finding in saved.get("findings") or []:
                    candidate = written.get(finding["finding_id"])
                    # A sentence edited while the job ran keeps its own state: a
                    # controlled form of the old wording represents nothing.
                    if candidate is not None and candidate.get(
                            "sentence_sha256") == corpus_text.text_sha256(
                            finding.get("sentence") or ""):
                        finding["cnl"] = candidate
                store.save(saved)
        except Exception as exc:
            self.log.exception("Writing controlled sentences for %s failed", identifier)
            return f"Controlled sentences failed: {exc}"
        if not report["findings"]:
            return "Controlled sentences are current."
        return (f"Wrote {report['written']} controlled sentence(s): {report['parsed']} parse, "
                f"{report['invalid']} do not, {report['refused']} refused"
                + (f", {report['failed']} failed." if report["failed"] else "."))

    def work(self, identifier, step, profile):
        """Run one queued job to the end. Never raises: a failure is saved on the paper."""
        store, engine = self.store, self.engine
        try:
            directory = store.directory(identifier)
            if step == "convert":
                with store.lock:
                    conversion = store.read(identifier).get("conversion", DEFAULT_CONVERSION)
                result = engine.convert(directory, self.reporter(identifier), conversion)
                with store.lock:
                    state = store.read(identifier)
                    incoming_source = result.get("source_document")
                    merged_source = (
                        source_lookup.merge_converted(
                            state.get("source_document"), incoming_source
                        )
                        if incoming_source
                        else state.get("source_document")
                    )
                    merged_citation = (
                        source_lookup.citation((merged_source or {}).get("record"))
                        or result.get("citation")
                        or state.get("citation")
                    )
                    state.update({**result, "source_document": merged_source, "citation": merged_citation})
                    store.save(state)
                # The document now has a canonical text, so it has a corpus
                # identity: content hashes, the text extraction version and the
                # offsets every passage will be recorded against. Built after
                # the conversion is saved, never as part of saving it: this is
                # the slowest step in the tool, and a corpus that would not
                # build must not be a reason to pay for it twice.
                self.build_corpus(identifier, directory, "convert")
                found = len(result["sections"])
                chosen = sum(1 for entry in result["sections"] if entry["include"])
                levels = len({entry["depth"] for entry in result["sections"]})
                message = (f"Converted with {result['converted_with']}. {found} sections found "
                           f"across {levels} heading level{'s' if levels != 1 else ''}, "
                           f"{chosen} selected. Choose the sections to synthesize, "
                           "then generate sentences.")
            elif step == "extract":
                with store.lock:
                    saved = store.read(identifier)
                    include = selected_sections(saved)
                    # What the sections on screen were actually read from, which
                    # is not the dropdown if it was changed without converting.
                    conversion = saved.get("converted_with") or "flat"
                warp = self.warp_of(saved)
                extract_kwargs = {
                    "predicate_group": saved["predicate_group"],
                    "schema": warp.schema,
                    "prompts": warp.prompts,
                    "caller": self.caller_for(profile, "extract"),
                }
                # Pass verified Study Design context + cited option when the
                # engine supports them (keeps fake test pipelines compatible).
                import inspect
                sig = inspect.signature(engine.extract_warp)
                if "design_context" in sig.parameters:
                    extract_kwargs["design_context"] = warp_design.for_extract(saved)
                if "include_cited" in sig.parameters:
                    extract_kwargs["include_cited"] = bool(saved.get("extract_include_cited", False))
                result = engine.extract_warp(directory, profile, self.reporter(identifier),
                                             include, conversion, **extract_kwargs)
                with store.lock:
                    state = store.read(identifier)
                    incoming_source = result.get("source_document")
                    merged_source = (
                        source_lookup.merge_converted(
                            state.get("source_document"), incoming_source
                        )
                        if incoming_source
                        else state.get("source_document")
                    )
                    merged_citation = (
                        source_lookup.citation((merged_source or {}).get("record"))
                        or state.get("citation")
                        or result.get("citation")
                    )
                    state.update({**result, "source_document": merged_source, "citation": merged_citation})
                    store.save(state)
                # One run record, its exact prompt, and each sentence's source
                # passages located in the canonical text - after the sentences
                # are safely saved, for the same reason as the conversion.
                registered = self.build_corpus(identifier, directory, "extract")
                message = f"Generated {len(result['findings'])} sentences."
                if registered.get("error"):
                    message += (" They are saved, but the corpus record could not be built: "
                                f"{registered['error']}")
                else:
                    message += (f" {registered['passages']} source passages located."
                                + (f" {registered['unplaced_quotations']} quotation(s) could not "
                                   "be placed in the article." if registered["unplaced_quotations"]
                                   else ""))
                # Alignments are generated alongside the sentences, in the same
                # job and with the same model: they describe the sentence this
                # run just wrote. The sentences are already saved, so a failure
                # here costs the alignment calls and nothing else.
                message += " " + self.align_sentences(identifier, directory, profile)
                # The parser needs no model, so it runs here too: the
                # grammar of these sentences is the same evidence as
                # their alignment, and costs nothing to collect.
                message += " " + self.parse_sentences(identifier, directory)
                message += " " + self.write_controlled_sentences(identifier, directory, profile)
                # Extract study design from Methods only when the paper does
                # not already have a study design record (so verified or edited
                # Stage 2 / Pass 1 study details are preserved).
                with store.lock:
                    existing_design = store.read(identifier).get("design")
                if not isinstance(existing_design, dict) or existing_design.get("error"):
                    message += " " + self.design_paper(identifier, directory, profile)
                # A second model reads the sentences the first one wrote. Last
                # in the job and reported rather than raised: the sentences,
                # their alignments and their parses are already saved, so a
                # judge that fails costs its own calls and nothing else.
                with store.lock:
                    judge = self.judge_profile_of(store.read(identifier))
                message += " " + self.judge_sentences(identifier, judge)
                message += " Review them below."
            elif step == "judge":
                with store.lock:
                    judge = self.judge_profile_of(store.read(identifier))
                message = self.judge_sentences(identifier, judge, refresh=True)
                message += " " + self.judge_annotations(identifier, judge, refresh=True)
            elif step == "align":
                message = self.align_sentences(identifier, directory, profile, refresh=True)
                message += " " + self.parse_sentences(identifier, directory)
                message += " " + self.write_controlled_sentences(identifier, directory, profile,
                                                                 refresh=True)
            elif step == "design":
                message = self.design_paper(identifier, directory, profile)
            elif step == "assemble":
                message = self.assemble_paper(identifier)
            else:
                message = self.annotate_warp(identifier, directory, profile)
            with store.lock:
                state = store.read(identifier)
                state.update(busy=False, message=message, version=state["version"] + 1)
                store.save(state)
        except Exception as exc:
            self.log.exception("Background %s failed", step)
            with store.lock:
                state = store.read(identifier)
                state.update(busy=False, error=str(exc), message="The job failed. You can retry.",
                             version=state["version"] + 1)
                store.save(state)

    def design_paper(self, identifier, directory, profile):
        """Extract the study design record from the converted text; never raises.

        A record already there (verified or not) is kept in `design_history`;
        a failure is saved as a record with its error, so the page says why."""
        with self.store.lock:
            state = self.store.read(identifier)
        markdown = corpus.read_canonical(directory, state)
        if not markdown:
            return "Study design not extracted: the converted text is missing."
        self.progress(identifier, "Reading the methods for the study design.")
        try:
            warp = self.warp_of(state)
            article_doi = ((state.get("source_document") or {}).get("record") or {}).get("doi")
            record = warp_design.extract(self.caller_for(profile, "extract"), markdown,
                                         citation=state.get("citation") or "",
                                         label=f"{identifier}-design",
                                         prompts=warp.prompts if warp is not None else None,
                                         article_doi=article_doi)
            record["model"] = copy.deepcopy(profile)
            n_studies = len(record.get("studies") or [])
            message = (f"Study design: {n_studies} study record(s), {len(record['facts'])} context facts. "
                       "Check and verify before exporting or annotating.")
        except Exception as exc:  # recorded, never raised: the sentences are saved
            self.log.exception("Study design extraction failed")
            record = warp_design.failed(str(exc))
            message = f"Study design not extracted: {exc}"
        with self.store.lock:
            saved = self.store.read(identifier)
            if saved.get("design"):
                saved.setdefault("design_history", []).append(saved["design"])
            saved["design"] = record
            self.store.save(saved)
        return message

    def assemble_paper(self, identifier):
        """The paper's draft StatementSet from current annotations; no model."""
        store = self.store
        with store.lock:
            state = store.read(identifier)
        self.progress(identifier, "Assembling the paper and running WARP's checks.")
        warp = self.warp_of(state)
        assembly = warp.assemble(state, profile=self.profile_of(state), reviewer=self.reviewer,
                                 workdir=store.directory(identifier))
        with store.lock:
            saved = store.read(identifier)
            saved["assembly"] = assembly
            store.save(saved)
        if assembly.get("error"):
            return f"Paper not assembled: {assembly['error']}."
        statements = sum(len(assembly["statement_set"].get(g.statements_slot) or [])
                         for g in warp.schema.groups)
        return (f"Paper assembled: {statements} statements, "
                f"{assembly['validation']['errors']} errors, "
                f"{len(assembly['excluded'])} excluded.")

    def annotate_warp(self, identifier, directory, profile):
        """Fit every verified sentence whose annotation is missing, failed or stale.

        Each result is saved as soon as it exists, so a failure later in the
        run never discards an earlier success; a sentence edited after the job
        started is left alone (its result would answer the old wording)."""
        store = self.store
        with store.lock:
            state = store.read(identifier)
        warp = self.warp_of(state)
        context = warp.context(state, profile)
        todo = [f for f in state["findings"] if review_state.needs_fit(state, f, context)]
        caller = self.caller_for(profile, "annotate") if todo else None
        gateway = self.gateway_factory(directory) if self.gateway_factory and todo else None
        errors = 0
        for index, finding in enumerate(todo, 1):
            self.progress(identifier, f"Annotating {index} of {len(todo)} verified sentences "
                                      f"({finding['finding_id']}).")
            started_revision = finding["revision"]
            envelope = warp.annotate_finding(directory, state, finding, profile, caller,
                                             gateway=gateway, progress=self.reporter(identifier),
                                             extra_search=self.extra_search)
            errors += bool(envelope.get("error"))
            with store.lock:
                saved = store.read(identifier)
                target = next(f for f in saved["findings"]
                              if f["finding_id"] == finding["finding_id"])
                if target["revision"] != started_revision or target["review"] != "verified":
                    continue
                previous = target.get("annotation")
                if envelope.get("error") and isinstance(previous, dict) \
                        and not previous.get("error"):
                    # A failed retry keeps the annotation that was there, with the failure noted.
                    previous.setdefault("failed_attempts", []).append(
                        {"at": now(), "error": envelope["error"]})
                else:
                    target["annotation"] = envelope
                store.save(saved)
        # A second model reads the fits the first one made. After every fit is
        # saved and before assembly, which needs no model and does not consult
        # a verdict: a judgement changes what a reviewer sees, not what
        # assembles.
        with store.lock:
            judge = self.judge_profile_of(store.read(identifier))
        judged = (self.judge_annotations(identifier, judge,
                                         findings=[f["finding_id"] for f in todo]) if todo else "")
        assembled = self.assemble_paper(identifier)
        if errors:
            return (f"Annotation finished with {errors} failure(s); click Annotate to retry them. "
                    f"{judged} {assembled}".strip())
        return f"Annotation complete: {len(todo)} annotated. {judged} {assembled}".strip()
