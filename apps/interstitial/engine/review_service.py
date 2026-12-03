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
    warp_judge,
)
from apps.interstitial.engine.paper_store import PaperNotFound, now
from apps.interstitial.engine.schema_test_support import mint_identifiers
from apps.interstitial.engine.web_grounding import VERSION as GROUNDING_VERSION
from apps.interstitial.engine.web_pipeline import (
    CONVERSIONS,
    DEFAULT_CONVERSION,
    backfill_rosetta,
    make_caller,
)

# What `defaults.judge` (or a paper's judge selection) says when no second
# model should look at the work. A model key is never this word.
NO_JUDGE = "none"
# Parts of the pipeline a host may switch off per paper: the second model's
# judgement and the controlled sentences. Both are evidence beside the work,
# never inputs to it, so a paper is complete without them.
OPTIONAL_PARTS = ("judge", "cnl")
STEPS = ("convert", "extract", "annotate", "assemble", "align", "judge")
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
    return review_state.freshness(state or {}, finding, context,
                                  legacy_grounding_version=GROUNDING_VERSION)["exportable"]


def reply(state, context=None):
    """A paper as the browser sees it: with the server's freshness on every finding."""
    return review_state.with_freshness(state, context, legacy_grounding_version=GROUNDING_VERSION)


def is_warp(state):
    return review_state.annotation_kind(state) == "warp"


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
    """`warp` (a warp_pipeline.WarpPipeline) makes WARP the default for new
    papers; `camo` (the synced CAMO assets) is then needed only to annotate
    legacy CAMO papers again. Without `warp`, new papers are CAMO papers, as
    before. `caller_factory(profile, step)`, `gateway_factory(directory)` and
    `parser_factory()` replace the model caller, the terminology gateway and
    the dependency parser (tests). `reviewer` is the name recorded when a
    request gives no `by=`. `switches(identifier)` returns which of
    OPTIONAL_PARTS are on for a paper (a part it leaves out is on); without
    it every part is on."""

    def __init__(self, *, config, store, engine, submit, warp=None, camo=None,
                 caller_factory=None, gateway_factory=None, parser_factory=None,
                 reviewer=None, logger=None, switches=None):
        self.config = config
        self.store = store
        self.engine = engine
        self.submit = submit
        self.warp = warp
        self.camo = camo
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

    def group_names(self):
        return {g.name for g in self.warp.schema.groups} if self.warp is not None else set()

    def profile_of(self, state, step="annotate"):
        key = (state.get("models") or {}).get(step)
        models = self.config["models"]
        return copy.deepcopy(models.get(key)) if key in models else None

    def judge_prompts(self):
        """The judging prompts: the WARP pipeline's, so there is one copy, and
        the file's own on a CAMO-only server that has no pipeline."""
        return self.warp.judge_prompts if self.warp is not None else warp_judge.load_prompts()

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
        if self.warp is not None and is_warp(state):
            return self.warp.context(state, self.profile_of(state))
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

    def settings(self):
        warp, config = self.warp, self.config
        return dict(
            models={key: p.get("label", p["model"]) for key, p in config["models"].items()},
            defaults=config["defaults"], camo=self.camo, grounding_version=GROUNDING_VERSION,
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
                   "prompt_version": self.judge_prompts().version,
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

    def require_schema(self):
        """Refuse new papers when there is nothing to annotate them against."""
        if self.warp is None and not self.camo:
            raise ServiceError(503, "No schema is loaded. Run `python manage.py warp acquire`, "
                                    "then restart.")

    def upload(self, filename, content):
        """A new paper from a PDF's bytes. `filename` must already be safe to use."""
        warp, store = self.warp, self.store
        self.require_schema()
        if not content.startswith(b"%PDF-"):
            raise ServiceError(400, "This file does not have a PDF header.")
        identifier = store.new_identifier()
        directory = store.create(identifier)
        (directory / "article.pdf").write_bytes(content)
        filename = filename or "article.pdf"
        if warp is not None:
            # New papers are WARP papers, against the pinned snapshot.
            state = review_state.new_state(identifier, filename,
                                           schema={"kind": "warp", "dependency": warp.provenance()},
                                           models=self.config["defaults"],
                                           conversion=DEFAULT_CONVERSION)
            state.update(busy=False, message="Choose a predicate group, then convert the PDF.")
        else:
            state = dict(id=identifier, filename=filename,
                         created=now(), updated=now(), version=0, busy=True, error=None,
                         message="Queued for convert.", findings=[], sections=None, camo=self.camo,
                         conversion=DEFAULT_CONVERSION, converted_with=None, source_document=None,
                         models=copy.deepcopy(self.config["defaults"]))
        with store.lock:
            store.save(state)
            # New WARP papers start with the predicate choice, then explicit conversion.
            if not is_warp(state):
                self.submit(identifier, "convert", None)
        return self.show(state)

    def document(self, identifier):
        with self.store.lock:
            state = self.read(identifier)
            return self.show(state if is_warp(state) else backfill_rosetta(state))

    def update(self, identifier, body, *, by=None):
        """Sentence edits and review decisions, and the paper's settings."""
        body = body or {}
        warp, config, store = self.warp, self.config, self.store
        with store.lock:
            state = self.editable_state(identifier, body)
            by_id = {f["finding_id"]: f for f in state["findings"]}
            for edit in body.get("findings", []):
                if edit.get("finding_id") not in by_id:
                    raise ServiceError(400, "Unknown sentence.")
                finding = by_id[edit["finding_id"]]
                sentence = edit.get("sentence", finding["sentence"])
                decision = edit.get("review", finding["review"])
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
                if not is_warp(state) or warp is None:
                    raise ServiceError(400, "Predicate groups apply to WARP papers.")
                if state.get("predicate_group_locked") or "extraction" in state \
                        or state["findings"]:
                    raise ServiceError(409, "The predicate group is fixed once sentence "
                                            "generation starts. Upload the PDF again to choose "
                                            "another group.")
                group = body["predicate_group"]
                if not isinstance(group, str) or group not in self.group_names():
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
        if not is_warp(state) or self.warp is None:
            raise ServiceError(400, "Annotation review applies to WARP papers.")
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
            self.warp.review(finding, by=self.who(by), decision=decision)
            state["version"] += 1
            if state.get("assembly"):
                state["assembly"]["stale"] = True
            self.store.save(state)
            return self.show(state)

    def correct_annotation(self, identifier, finding_id, body, *, by=None):
        body = body or {}
        with self.store.lock:
            state, finding = self.editable_annotation(identifier, finding_id, body)
            try:
                self.warp.correct(state, finding, by=self.who(by),
                                  corrections=body.get("corrections") or [],
                                  records=body.get("records"), note=str(body.get("note") or ""))
            except ValueError as exc:
                raise ServiceError(400, str(exc))
            state["version"] += 1
            if state.get("assembly"):
                state["assembly"]["stale"] = True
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
        warp, config, store = self.warp, self.config, self.store
        if step not in STEPS:
            raise ServiceError(404)
        with store.lock:
            state = self.read(identifier)
            if state["busy"]:
                raise ServiceError(409, "A job is already running for this document.")
            if body.get("version") != state["version"]:
                raise ServiceError(409, "This document changed. Reload before starting a job.")
            if step in ("convert", "extract") and "extraction" in state:
                raise ServiceError(409, "Sentences already exist. Upload the PDF again for a "
                                        "fresh extraction.")
            if step == "convert" and is_warp(state):
                if warp is None or state.get("predicate_group") not in self.group_names():
                    raise ServiceError(400, "Choose a predicate group before converting the PDF.")
            if step == "extract":
                # Converting inside extraction would quietly send the whole
                # article, so a document whose conversion failed is converted
                # again rather than extracted past a choice it never offered.
                if not state.get("sections"):
                    raise ServiceError(409, "Convert the PDF first.")
                if not selected_sections(state):
                    raise ServiceError(400, "Select at least one section to synthesize.")
                if is_warp(state):
                    if warp is None or state.get("predicate_group") not in self.group_names():
                        raise ServiceError(400, "Choose a predicate group before generating "
                                                "sentences.")
                    state["predicate_group_locked"] = True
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
            if step == "assemble" and (not is_warp(state) or warp is None):
                raise ServiceError(400, "Assembly applies to WARP papers.")
            if step == "annotate" and not is_warp(state) and not self.camo:
                raise ServiceError(503, "This is a legacy CAMO paper. Restart with --camo to "
                                        "annotate it again; it stays readable without.")
            profile = None
            if step not in ("convert", "assemble", "judge"):
                # Alignment reads the article and the sentence, which is the
                # extraction model's job, not the annotation model's.
                model_key = state["models"]["extract" if step == "align" else step]
                if model_key not in config["models"]:
                    raise ServiceError(400, "Select an available model first.")
                profile = copy.deepcopy(config["models"][model_key])
            state.update(busy=True, error=None, message="Queued for " + step + ".")
            store.save(state)
            self.submit(identifier, step, profile)
            return self.show(state)

    # -- downloads -----------------------------------------------------------

    def download(self, identifier, variant="full", *, text=True, drafts=False):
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
            # Both annotation kinds export, and so does a paper with nothing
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
        if is_warp(state):
            return self.download_warp(state, variant)
        return self.download_camo(state, variant)

    def download_warp(self, state, variant):
        """`schema`: the WARP StatementSet of accepted annotations, validated as
        written, or 409 with every reason. `full`: the review bundle, always."""
        from apps.interstitial.engine import warp_export
        warp = self.warp
        if warp is None:
            raise ServiceError(503, "WARP is not loaded.")
        statements_name, bundle_name = warp_export.filenames(state)
        workdir = self.directory(state["id"])
        try:
            data, export = warp_export.statement_export(warp, state, profile=self.profile_of(state),
                                                        reviewer=self.reviewer, workdir=workdir)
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

    def download_camo(self, state, variant):
        state = backfill_rosetta(state)
        records = []
        for finding in state["findings"]:
            if not current_annotation(finding):
                continue
            annotation = finding["annotation"]
            # Minting is idempotent, so this is a no-op for anything annotated
            # since wrap_graph started doing it, and brings older stored graphs
            # up to mosaic-wide identifiers without reannotating them.
            result = dict(annotation["result"])
            if result.get("graph"):
                result["graph"] = mint_identifiers(result["graph"])
            if variant == "schema":
                # The Rosetta sentence rides along: it is the one line that says
                # what the graph claims, which is what reading by hand is for.
                records.append(dict(finding_id=finding["finding_id"], sentence=finding["sentence"],
                                    rosetta=(result.get("rosetta") or {}).get("sentence"),
                                    fit=result.get("fit"), graph=result.get("graph")))
                continue
            records.append(dict(finding_id=finding["finding_id"], sentence=finding["sentence"],
                                original_sentence=finding["original_sentence"],
                                source_span=finding["source_span"],
                                model=annotation["model"], annotated_at=annotation["created"],
                                **{k: v for k, v in result.items()
                                   if k not in ("finding_id", "sentence")}))
        if not records:
            raise ServiceError(400, "No current, verified annotations to download.")
        source = state.get("source_document") or {}
        header = dict(article=state["filename"], citation=state.get("citation", ""),
                      source_document=source.get("record") or None, exported_at=now(),
                      camo={k: v for k, v in state["camo"].items() if k != "snapshot"})
        if variant == "schema":
            payload = dict(format="interstitial-camo-graphs/1", **header, graphs=records)
        else:
            payload = dict(
                format="interstitial-camo-review/1", **header,
                source_document_provenance=source.get("provenance") or None,
                source_document_lookup={k: v for k, v in source.items()
                                        if k in ("version", "crossref", "warnings", "study")}
                or None,
                extraction=state.get("extraction"), annotations=records,
                omitted=[dict(finding_id=f["finding_id"], review=f["review"],
                              reason="Not verified, not annotated, failed, or edited since "
                                     "annotation.")
                         for f in state["findings"] if not current_annotation(f)])
        data = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False).encode("utf-8")
        suffix = ".camo.yaml" if variant == "full" else ".camo.schema.yaml"
        return Download(data, "application/yaml", Path(state["filename"]).stem + suffix)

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
            # A judgement reads one sentence and its passage, not the article,
            # so the annotation token budget is the right one for it.
            report = warp_judge.run(self.caller_for(judge, "annotate"), state,
                                    findings=findings, refresh=refresh, judge_model=judge,
                                    schema=self.warp.schema if self.warp is not None else None,
                                    prompts=self.judge_prompts(),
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
                judge_model=judge, prompts=self.judge_prompts(),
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
        store, engine, warp = self.store, self.engine, self.warp
        try:
            directory = store.directory(identifier)
            if step == "convert":
                with store.lock:
                    conversion = store.read(identifier).get("conversion", DEFAULT_CONVERSION)
                result = engine.convert(directory, self.reporter(identifier), conversion)
                with store.lock:
                    state = store.read(identifier)
                    state.update(result)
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
                if is_warp(saved):
                    result = engine.extract_warp(directory, profile, self.reporter(identifier),
                                                 include, conversion,
                                                 predicate_group=saved["predicate_group"],
                                                 schema=warp.schema, prompts=warp.prompts)
                else:
                    result = engine.extract(directory, profile, self.reporter(identifier), include,
                                            conversion, (saved.get("camo") or {}).get("snapshot"))
                with store.lock:
                    state = store.read(identifier)
                    state.update(result)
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
                if is_warp(store.read(identifier)):
                    message += " " + self.judge_annotations(identifier, judge, refresh=True)
            elif step == "align":
                message = self.align_sentences(identifier, directory, profile, refresh=True)
                message += " " + self.parse_sentences(identifier, directory)
                message += " " + self.write_controlled_sentences(identifier, directory, profile,
                                                                 refresh=True)
            elif step == "assemble":
                message = self.assemble_paper(identifier)
            elif is_warp(store.read(identifier)):
                message = self.annotate_warp(identifier, directory, profile)
            else:
                message = self.annotate_camo(identifier, directory, profile)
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

    def annotate_camo(self, identifier, directory, profile):
        """Annotate a legacy CAMO paper's verified sentences again."""
        store, engine = self.store, self.engine
        with store.lock:
            state = store.read(identifier)
        selected = []
        for finding in state["findings"]:
            if finding["review"] != "verified":
                continue
            if current_annotation(finding) and finding["annotation"].get("model") == profile:
                grounding = finding["annotation"]["result"]["grounding"]
                if grounding.get("status") == "complete":
                    continue
                # Repeat the lookups for a reviewable result, but keep the
                # annotation we have unless they actually answer differently.
                selected.append((finding, grounding))
            else:
                selected.append((finding, None))
        engine.progress = self.reporter(identifier)
        annotate = engine.prepare_annotation(directory, state, profile) if selected else None
        errors = 0
        for index, (finding, previous) in enumerate(selected, 1):
            self.progress(identifier, f"{'Rechecking' if previous else 'Annotating'} "
                                      f"{index} of {len(selected)} verified sentences.")
            annotation = dict(revision=finding["revision"], model=profile, created=now())
            try:
                result = annotate(finding, previous)
                if result is None:
                    continue
                annotation["result"] = result
            except Exception as exc:
                errors += 1
                if previous is not None:
                    # A failed recheck must not destroy the result we had.
                    continue
                annotation["error"] = str(exc)
            with store.lock:
                saved = store.read(identifier)
                target = next(f for f in saved["findings"]
                              if f["finding_id"] == finding["finding_id"])
                target["annotation"] = annotation
                store.save(saved)
        with store.lock:
            completed = store.read(identifier)
        needs_review = sum(1 for f in completed["findings"] if current_annotation(f) and
                           f["annotation"]["result"]["grounding"].get("status") != "complete")
        if errors:
            return f"Annotation complete. {errors} failed; click Annotate to retry failures."
        if needs_review:
            return (f"Annotation complete. {needs_review} need ontology review; see the result "
                    "warnings. Annotate again repeats the lookups and only refits if they change.")
        return "Annotation complete. Your YAML is ready to download."

    def assemble_paper(self, identifier):
        """The paper's draft StatementSet from current annotations; no model."""
        store = self.store
        with store.lock:
            state = store.read(identifier)
        self.progress(identifier, "Assembling the paper and running WARP's checks.")
        assembly = self.warp.assemble(state, profile=self.profile_of(state), reviewer=self.reviewer,
                                      workdir=store.directory(identifier))
        with store.lock:
            saved = store.read(identifier)
            saved["assembly"] = assembly
            store.save(saved)
        if assembly.get("error"):
            return f"Paper not assembled: {assembly['error']}."
        statements = sum(len(v) for k, v in assembly["statement_set"].items()
                         if k.endswith("_statements"))
        return (f"Paper assembled: {statements} statements, "
                f"{assembly['validation']['errors']} errors, "
                f"{len(assembly['excluded'])} excluded.")

    def annotate_warp(self, identifier, directory, profile):
        """Fit every verified sentence whose annotation is missing, failed or stale.

        Each result is saved as soon as it exists, so a failure later in the
        run never discards an earlier success; a sentence edited after the job
        started is left alone (its result would answer the old wording)."""
        store, warp = self.store, self.warp
        with store.lock:
            state = store.read(identifier)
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
                                             gateway=gateway, progress=self.reporter(identifier))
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
