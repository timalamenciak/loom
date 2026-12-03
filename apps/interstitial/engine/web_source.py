"""CAMO SourceDocument metadata: read from the article, checked against Crossref.

Two passes, because they need different things and fail differently.

The bibliographic pass runs at conversion time and needs no model: a paper
almost always prints its own DOI, and Crossref will then state the title,
authors, year and journal authoritatively. That is worth having before any model
call is paid for, if only to confirm the right PDF was uploaded.

The study pass runs with extraction and does need a model, because where and
when the fieldwork happened, how it was designed and how much was sampled are
claims in the text that no bibliographic service holds.

Nothing here invents. A field is either read from the article, stated by
Crossref, or absent, and the record says which for every field it carries.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlencode

from apps.interstitial.engine.vocab_sources import HttpCache, LookupError, normalize

VERSION = "camo-source-document/1"
CROSSREF = "https://api.crossref.org/works"

# A DOI as it is printed. The trailing class excludes the full stop and bracket
# that routinely end the sentence a DOI sits in.
DOI = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]*[A-Za-z0-9])")

# Fields Crossref is authoritative for. Everything else in SourceDocument is a
# claim the paper makes about its own study, which only the paper can answer.
BIBLIOGRAPHIC = ("doi", "title", "authors", "year", "journal")

STUDY_SCHEMA = {
    "type": "object",
    "required": ["study_design", "is_sampling_effort_reported"],
    "additionalProperties": False,
    "properties": {
        "title": {"type": "string", "description": "Title as printed on the article"},
        "authors": {"type": "array", "items": {"type": "string"},
                    "description": "Authors as printed, one per entry"},
        "year": {"type": "integer", "description": "Publication year as printed"},
        "journal": {"type": "string", "description": "Journal or venue as printed"},
        "doi": {"type": "string", "description": "DOI as printed, bare (10.xxxx/...)"},
        "pmid": {"type": "string", "description": "PubMed ID if the article prints one"},
        "study_country": {"type": "string",
                          "description": "Country or countries the fieldwork was done in"},
        "study_state_or_province": {"type": "string",
                                    "description": "State, province or comparable region"},
        "study_coordinates": {
            "type": "array",
            "description": "One entry per reported centroid or bounded study area",
            "items": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "latitude": {"type": "number"}, "longitude": {"type": "number"},
                    "elevation_m": {"type": "number"},
                    "coordinate_uncertainty_m": {"type": "number"},
                    "bbox_north": {"type": "number"}, "bbox_south": {"type": "number"},
                    "bbox_east": {"type": "number"}, "bbox_west": {"type": "number"},
                    "geodetic_datum": {"type": "string"}}}},
        "study_period_start": {"type": "string",
                               "description": "When data collection began, ISO 8601, "
                                              "year-only is fine. Never the publication date"},
        "study_period_end": {"type": "string", "description": "When data collection ended"},
        "study_duration_months": {"type": "number",
                                  "description": "Only if the paper states a duration "
                                                 "it does not give dates for"},
        "study_temporal_note": {"type": "string",
                                "description": "Temporal context that fits no field above"},
        "study_design": {"type": "string",
                         "description": "One EvidenceTypeEnum value, or \"\" if unclear"},
        "sample_size_value": {"type": "number"},
        "sample_size_unit": {"type": "string",
                             "description": "Unit of sample_size_value, e.g. plots, individuals"},
        "sampling_effort_protocol": {"type": "string",
                                     "description": "How sampling effort was determined"},
        "is_sampling_effort_reported": {
            "type": "boolean",
            "description": "False when the paper never reports its sampling effort. "
                           "False is informative; do not guess true"},
    },
}

STUDY_PROMPT = """You read the front matter and methods of one research article and record what it
says about itself and about the study it reports.

Record only what the article states. Leave a field out rather than infer it:
an absent field is a fact about the paper, and a guessed one is a fabrication
that will be read as the paper's own claim.

Notes on particular fields:
- study_period_start and study_period_end are when the fieldwork or the
  measurements happened, never the publication date. A year on its own is fine.
- study_coordinates: only coordinates the article prints. Convert
  degrees/minutes/seconds to decimal degrees. One entry per site or bounded
  area; do not average several sites into one point.
- study_design must be one of the EvidenceTypeEnum values listed below, or an
  empty string if none of them fits what the article describes.
- is_sampling_effort_reported is false when the article never says how much it
  sampled. Say so rather than leaving it out; a silent gap and a reported
  absence are different findings.

EvidenceTypeEnum values:
{evidence_types}

Return JSON only, matching the output schema."""


def article_body(markdown, sections=None):
    """Everything before the reference list, where a paper's own identity sits."""
    from apps.interstitial.engine.extract_findings import (
        HEADING_LINE,
        is_reference_section,
    )

    for match in HEADING_LINE.finditer(markdown):
        if is_reference_section(match.group(2)):
            return markdown[:match.start()]
    return markdown


def find_doi(markdown, sections=None):
    """The article's own DOI: the one its own pages keep repeating.

    The reference list is excluded, because it is full of other papers' DOIs.
    Within what is left, the article's own DOI is the one that recurs - a
    journal prints it in the page furniture on every page - while a DOI the
    article cites in passing appears once. Murphy 2005 is the case that settled
    this: its own DOI is printed twice, but the first time at 11,000 characters
    in, so taking the first match inside a front-matter window found nothing at
    all. Ties fall back to the earliest, which is the title page.
    """
    body = article_body(markdown, sections)
    found = [doi.rstrip(".") for doi in DOI.findall(body)]
    if not found:
        return None
    counts = Counter(found)
    return max(counts, key=lambda doi: (counts[doi], -body.find(doi)))


def printed_title(sections):
    """The article's title as printed, even when text runs under the heading.

    extract_findings.document_title is deliberately strict - it calls a heading
    the title only when nothing runs under it, so that an author line is never
    handed to the extraction prompt as the title. Murphy 2005 runs its author
    and affiliation under the title heading and so has no title by that rule.
    For a Crossref search an approximate title is far better than none, and the
    first real heading is it.
    """
    for heading, _ in sections or []:
        if heading and heading != "Front matter":
            return heading
    return None


def names(author):
    """Crossref's author object as the article would print the name."""
    if author.get("name"):
        return str(author["name"])
    parts = [author.get("given"), author.get("family")]
    return " ".join(str(part) for part in parts if part).strip()


def from_crossref(work):
    """Crossref's record mapped onto the CAMO SourceDocument slots it answers."""
    issued = (work.get("issued") or {}).get("date-parts") or [[]]
    year = issued[0][0] if issued and issued[0] else None
    titles = [t for t in (work.get("title") or []) if t]
    journals = [t for t in (work.get("container-title") or []) if t]
    record = {
        "doi": (work.get("DOI") or "").lower() or None,
        "title": re.sub(r"\s+", " ", titles[0]).strip() if titles else None,
        "authors": [name for name in (names(a) for a in work.get("author") or []) if name],
        "year": int(year) if isinstance(year, int) else None,
        "journal": journals[0] if journals else None,
    }
    return {key: value for key, value in record.items() if value not in (None, [], "")}


class Crossref:
    """Crossref's REST API, cached on disk like every other lookup here.

    No mailto parameter: that is Crossref's "polite pool", and the address it
    wants is the user's. Only a DOI or a title goes out, both of which are
    published facts about the article, and never anything about the reader.
    """

    def __init__(self, directory):
        self.http = HttpCache(Path(directory))

    def by_doi(self, doi):
        payload = self.http.get(f"{CROSSREF}/{quote(doi, safe='')}")
        work = (payload or {}).get("message")
        return work if isinstance(work, dict) else None

    def by_title(self, title, year=None):
        query = {"query.bibliographic": title, "rows": "5"}
        payload = self.http.get(f"{CROSSREF}?{urlencode(query)}")
        items = ((payload or {}).get("message") or {}).get("items") or []
        best, score = None, 0.0
        for work in items:
            candidate = from_crossref(work)
            if not candidate.get("title"):
                continue
            agreement = title_agreement(title, candidate["title"])
            if year and candidate.get("year") and abs(candidate["year"] - year) > 1:
                agreement -= 0.2
            if agreement > score:
                best, score = work, agreement
        # A bibliographic query always answers with something. Only a title that
        # really is this article's is a match, so the bar is deliberately high.
        return (best, score) if score >= 0.85 else (None, score)


def title_agreement(one, other):
    """How far two titles agree, on their words, ignoring order and punctuation.

    Split on word characters rather than whitespace: normalize keeps a comma
    attached to the word in front of it, so "debris," and "debris" would count
    as different words and a title would disagree with itself over a comma.
    """
    first = set(re.findall(r"\w+", normalize(one or "")))
    second = set(re.findall(r"\w+", normalize(other or "")))
    if not first or not second:
        return 0.0
    return len(first & second) / len(first | second)


def reconcile(article, crossref, matched_on):
    """One record, plus a field-by-field account of where each value came from.

    Crossref wins on the bibliographic fields, because a published record of
    them beats an OCR of a title page. What the article said is kept beside it
    whenever the two differ, because a disagreement usually means the DOI is the
    wrong one rather than that the article is wrong about its own title.
    """
    record, provenance = {}, {}
    for key, value in (article or {}).items():
        if value not in (None, "", [], {}):
            record[key] = value
            provenance[key] = {"source": "article"}
    for key, value in (crossref or {}).items():
        if key not in BIBLIOGRAPHIC:
            continue
        said = record.get(key)
        if said is None:
            record[key] = value
            provenance[key] = {"source": "crossref"}
        elif agrees(key, said, value):
            record[key] = value
            provenance[key] = {"source": "crossref", "status": "agreed"}
        else:
            record[key] = value
            provenance[key] = {"source": "crossref", "status": "corrected",
                               "article_said": said}
    if record.get("doi"):
        record.setdefault("document_id", record["doi"])
        provenance.setdefault("document_id", provenance.get("doi", {"source": "article"}))
    return record, provenance, matched_on


def agrees(key, said, found):
    if key == "title":
        return title_agreement(str(said), str(found)) >= 0.75
    if key == "authors":
        article = {normalize(name).split()[-1] for name in said if normalize(name).split()}
        other = {normalize(name).split()[-1] for name in found if normalize(name).split()}
        return bool(article & other)
    if key == "doi":
        return str(said).lower().rstrip(".") == str(found).lower()
    return normalize(str(said)) == normalize(str(found))


def bibliographic(directory, markdown, sections):
    """The no-model pass: find the DOI, then ask Crossref what it is.

    Falls back to a bibliographic search on the title, which is accepted only on
    a strong agreement — Crossref answers every query with something.
    """
    found = find_doi(markdown, sections)
    title = printed_title(sections)
    article = {"doi": found} if found else {}
    if title:
        article["title"] = title
    crossref, matched_on, warnings = {}, None, []
    service = Crossref(Path(directory) / "crossref")
    work = None
    if found:
        try:
            work = service.by_doi(found)
            matched_on = "doi" if work else None
        except LookupError as exc:
            warnings.append(f"Crossref lookup for {found} failed: {exc}")
    if work is None and title:
        try:
            work, score = service.by_title(title)
            matched_on = "title" if work else None
            if work is None and score:
                warnings.append(f"No Crossref record matched the title closely enough "
                                f"(best agreement {score:.2f}).")
        except LookupError as exc:
            warnings.append(f"Crossref title search failed: {exc}")
    if work:
        crossref = from_crossref(work)
        if found and crossref.get("doi") and crossref["doi"] != found.lower():
            warnings.append(f"Crossref answered for {crossref['doi']}, not the printed {found}.")
        if (matched_on == "doi" and title and crossref.get("title")
                and title_agreement(title, crossref["title"]) < 0.5):
            warnings.append("The DOI found in the article resolves to a different title. "
                            "It may be a cited DOI rather than this article's.")
    record, provenance, matched_on = reconcile(article, crossref, matched_on)
    if not found:
        warnings.append("No DOI is printed outside the article's reference list.")
    return {"version": VERSION, "record": record, "provenance": provenance,
            "article": article,
            "crossref": {"matched_on": matched_on, "record": crossref,
                         "retrievals": service.http.log},
            "warnings": warnings}


# Sections worth sending to the study pass. A paper says where and when it
# worked in its front matter and methods; results and discussion only cost
# tokens and give the model room to infer what was never stated.
STUDY_SECTIONS = frozenset({None, "title", "abstract", "introduction", "methods"})


def study_text(sections, depths, limit=30000):
    """The front matter and methods, which is where a study describes itself."""
    from apps.interstitial.engine.extract_findings import (
        build_article_text,
        resolve_sections,
    )

    keys = resolve_sections(sections, depths)
    wanted = [index for index, key in enumerate(keys) if key in STUDY_SECTIONS]
    return build_article_text(sections, False, wanted, depths)[:limit]


def study(source, caller, camo, sections, depths):
    """The model pass: what the article says about its own study.

    Runs after the bibliographic pass and merges into it, so Crossref still
    wins on title, authors, year and journal even when the model reads them off
    the page too. Everything else the model returns is the article's own claim
    about itself and has nowhere else to come from.
    """
    from apps.interstitial.engine import schema_test_support as support

    values = list((camo.enums.get("EvidenceTypeEnum") or {}).get("permissible_values") or {})
    system = support.with_output_schema(
        STUDY_PROMPT.format(evidence_types="\n".join("- " + value for value in values)),
        STUDY_SCHEMA)
    payload, info = caller.call("source_document", system, study_text(sections, depths),
                                STUDY_SCHEMA, "source_document")
    fields = study_fields(payload, set(values))
    article = dict(source.get("article") or {})
    article.update(fields)
    crossref = (source.get("crossref") or {}).get("record") or {}
    record, provenance, _ = reconcile(article, crossref, None)
    return {**source, "record": record, "provenance": provenance, "article": article,
            "study": {"model": caller.model, "call": info}}


def citation(record):
    """A one-line citation, for the places that showed a bare filename before."""
    if not record:
        return None
    authors = record.get("authors") or []
    who = authors[0] if len(authors) == 1 else f"{authors[0]} et al." if authors else None
    parts = [who, f"({record['year']})" if record.get("year") else None,
             record.get("title"), record.get("journal")]
    line = ". ".join(part for part in parts if part)
    return re.sub(r"\s+", " ", line).strip(" .") or None


def study_fields(payload, evidence_types):
    """Keep what the model returned that CAMO can actually hold."""
    record = {}
    for key, value in (payload or {}).items():
        if value in (None, "", [], {}):
            continue
        if key == "study_design" and value not in evidence_types:
            continue
        if key == "is_sampling_effort_reported" and not isinstance(value, bool):
            continue
        record[key] = value
    return record
