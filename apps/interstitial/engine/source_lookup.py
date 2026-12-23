"""A paper's bibliographic record: read from the article, checked against Crossref.

It runs at conversion time and needs no model: a paper almost always prints
its own DOI, and Crossref will then state the title, authors, year and journal
authoritatively. That is worth having before any model call is paid for, if
only to confirm the right PDF was uploaded. The record becomes the paper's
EcoDocument when it is annotated (apps.warp.core.warp_fragment).

Nothing here invents. A field is either read from the article, stated by
Crossref, or absent, and the record says which for every field it carries.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlencode

from apps.warp.core.vocab_sources import HttpCache, LookupError, normalize

VERSION = "source-document/2"
CROSSREF = "https://api.crossref.org/works"

# A DOI as it is printed. The trailing class excludes the full stop and bracket
# that routinely end the sentence a DOI sits in.
DOI = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]*[A-Za-z0-9])")

# Fields Crossref is authoritative for.
BIBLIOGRAPHIC = ("doi", "title", "authors", "year", "journal")
EDITABLE = ("doi", "title", "authors", "year", "journal", "pmid")
_DOI_PREFIX = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.I)


def normalize_doi(raw: str) -> str:
    """Strip common URL/CURIE prefixes and validate a DOI string."""
    cleaned = _DOI_PREFIX.sub("", str(raw or "").strip()).strip().rstrip(".")
    match = DOI.fullmatch(cleaned)
    if not match:
        raise ValueError(f"Invalid DOI format: {raw!r}. Expected e.g. 10.1000/xyz123.")
    return cleaned.lower()


def from_document(record: dict, *, source: str = "ris") -> dict:
    """Build a source_document block from an inherited Document record (e.g. RIS)."""
    clean: dict = {}
    provenance: dict = {}
    for key in EDITABLE:
        val = (record or {}).get(key)
        if val in (None, "", []):
            continue
        if key == "authors":
            if not isinstance(val, (list, tuple)):
                continue
            items = [str(a).strip() for a in val if str(a).strip()]
            if not items:
                continue
            clean[key] = items
        elif key == "year":
            if isinstance(val, int) and not isinstance(val, bool):
                clean[key] = val
            else:
                continue
        elif key == "doi":
            clean[key] = _DOI_PREFIX.sub("", str(val).strip()).strip().rstrip(".").lower()
        else:
            text = str(val).strip()
            if not text:
                continue
            clean[key] = text
        provenance[key] = {"source": source}
    if clean.get("doi"):
        clean.setdefault("document_id", clean["doi"])
        provenance.setdefault("document_id", provenance["doi"])
    return {
        "version": VERSION,
        "record": clean,
        "provenance": provenance,
        "article": {},
        "crossref": {"matched_on": None, "record": {}, "retrievals": []},
        "warnings": [],
        "review": "pending",
        "history": [],
    }


def _has_authoritative_source(existing: dict | None) -> bool:
    if not isinstance(existing, dict) or not existing.get("record"):
        return False
    if existing.get("review") == "verified":
        return True
    prov = existing.get("provenance") or {}
    return any(
        (prov.get(k) or {}).get("source") in ("ris", "human", "document", "crossref")
        for k in EDITABLE
    )


def merge_converted(existing: dict | None, converted: dict) -> dict:
    """Merge a PDF conversion's bibliographic pass with an existing record.

    RIS-imported, manually edited, Crossref-established, or verified fields stay
    authoritative: PDF conversion never overwrites them, only fills blank slots
    and warns if the PDF's printed DOI disagrees with the inherited one.
    """
    if (
        isinstance(existing, dict)
        and existing.get("record")
        and (
            not isinstance(converted, dict)
            or (
                not converted.get("record")
                and not converted.get("article")
                and not converted.get("warnings")
            )
        )
    ):
        merged = dict(existing)
        merged.setdefault("review", "pending")
        merged.setdefault("history", list(existing.get("history") or []))
        return merged
    if not _has_authoritative_source(existing):
        merged = dict(converted)
        merged.setdefault("review", "pending")
        merged.setdefault("history", list((existing or {}).get("history") or []))
        return merged
    assert existing is not None
    record = dict(existing.get("record") or {})
    provenance = dict(existing.get("provenance") or {})
    warnings = list(existing.get("warnings") or [])
    conv_rec = converted.get("record") or {}
    conv_prov = converted.get("provenance") or {}
    for key in EDITABLE:
        if record.get(key) in (None, "", []) and conv_rec.get(key) not in (None, "", []):
            record[key] = conv_rec[key]
            provenance[key] = conv_prov.get(key) or {"source": "article"}
    if record.get("doi"):
        record["document_id"] = record["doi"]
        provenance.setdefault("document_id", provenance.get("doi", {"source": "ris"}))
    pdf_doi = (converted.get("article") or {}).get("doi")
    if pdf_doi and record.get("doi") and pdf_doi.lower() != str(record["doi"]).lower():
        msg = (
            f"The PDF prints DOI {pdf_doi}, which differs from this document's "
            f"DOI {record['doi']}. Check that the right PDF is attached."
        )
        if msg not in warnings:
            warnings.append(msg)
    return {
        "version": VERSION,
        "record": record,
        "provenance": provenance,
        "article": converted.get("article") or existing.get("article") or {},
        "crossref": (
            existing.get("crossref")
            if (existing.get("crossref") or {}).get("matched_on")
            else (
                converted.get("crossref")
                or existing.get("crossref")
                or {"matched_on": None, "record": {}, "retrievals": []}
            )
        ),
        "warnings": warnings,
        "review": existing.get("review", "pending"),
        "verified_by": existing.get("verified_by"),
        "verified_at": existing.get("verified_at"),
        "history": list(existing.get("history") or []),
    }


def lookup_by_doi(directory, raw_doi: str, existing: dict | None = None) -> dict:
    """Query Crossref directly for a user-supplied DOI and reconcile."""
    doi = normalize_doi(raw_doi)
    service = Crossref(Path(directory) / "crossref")
    warnings: list[str] = []
    work = None
    try:
        work = service.by_doi(doi)
    except LookupError as exc:
        warnings.append(f"Crossref lookup for {doi} failed: {exc}")
    if not work:
        if not warnings:
            warnings.append(f"No Crossref record found for {doi}.")
        return {
            "found": False,
            "doi": doi,
            "version": VERSION,
            "record": dict((existing or {}).get("record") or {}),
            "provenance": dict((existing or {}).get("provenance") or {}),
            "article": dict((existing or {}).get("article") or {}),
            "crossref": {"matched_on": None, "record": {}, "retrievals": service.http.log},
            "warnings": warnings,
        }
    crossref = from_crossref(work)
    if crossref.get("doi") and crossref["doi"] != doi:
        warnings.append(f"Crossref answered for {crossref['doi']}, not {doi}.")
    prior = dict((existing or {}).get("record") or {})
    prior_prov = dict((existing or {}).get("provenance") or {})
    record, provenance, matched_on = reconcile(
        (existing or {}).get("article") or {}, crossref, "doi"
    )
    if prior.get("pmid") and not record.get("pmid"):
        record["pmid"] = prior["pmid"]
        provenance["pmid"] = prior_prov.get("pmid") or {"source": "human"}
    return {
        "found": True,
        "doi": doi,
        "version": VERSION,
        "record": record,
        "provenance": provenance,
        "article": dict((existing or {}).get("article") or {}),
        "crossref": {"matched_on": matched_on, "record": crossref, "retrievals": service.http.log},
        "warnings": warnings,
    }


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
    """Crossref's record mapped onto the bibliographic fields it answers."""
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


