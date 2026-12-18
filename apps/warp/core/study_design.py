"""Pass 0 deterministic helpers for EcoStudy: design preview and dataset DOIs.

`derive_study_design_preview` mirrors WARP's `warp-study-design/1` rule
(`scripts/appraisal_lib.py`) so the UI can show an instant read-only preview
while WARP's own `derive_studies.py` remains authoritative on assembly/export.

`extract_dataset_dois` finds candidate dataset DOIs (Dryad, Zenodo, Figshare,
OSF, EDI, PANGAEA, GBIF, DataONE, etc., or any DOI in a Data Availability
section) outside the reference list and excluding the paper's own DOI.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# Known ecological & general data-repository DOI prefixes.
DATASET_DOI_PREFIXES = (
    "10.5061/",  # Dryad
    "10.5281/",  # Zenodo
    "10.6084/",  # Figshare
    "10.17605/",  # OSF
    "10.6073/",  # EDI (Environmental Data Initiative)
    "10.1594/",  # PANGAEA
    "10.15468/",  # GBIF
    "10.5063/",  # KNB / DataONE
    "10.18739/",  # Arctic Data Center
    "10.7910/",  # Harvard Dataverse
    "10.17632/",  # Mendeley Data
    "10.4225/",  # Australian Research Data Commons
    "10.25338/",  # Dryad (UC Davis)
)

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]*[A-Za-z0-9])")
_HEADING_RE = re.compile(r"(?m)^(#{1,6})\s+(.+?)\s*$")
_REF_HEADING = re.compile(
    r"^(?:references|bibliography|literature cited|works cited)\b", re.I
)
_DATA_HEADING = re.compile(
    r"(?:data availability|open research|data accessibility|data deposition|"
    r"supporting information|supplementary|code availability)",
    re.I,
)


def derive_study_design_preview(study: dict[str, Any] | None) -> str | None:
    """Preview WARP's `warp-study-design/1` derived `study_design` from
    `has_comparator`, `has_before_period` and `randomised`."""
    if not isinstance(study, dict):
        return None
    comp = study.get("has_comparator")
    before = study.get("has_before_period")
    rand = study.get("randomised")
    if comp == "no":
        if rand == "yes":
            return "other"
        if before == "yes":
            return "before_after"
        if before == "no":
            return "after_only"
        return None
    if comp != "yes" or before not in ("yes", "no") or rand not in ("yes", "no"):
        return None
    if rand == "yes":
        return (
            "randomised_before_after_control_impact"
            if before == "yes"
            else "randomised_control_impact"
        )
    return "before_after_control_impact" if before == "yes" else "control_impact"


def extract_dataset_dois(
    markdown: str, *, exclude_dois: Iterable[str] = ()
) -> list[str]:
    """Return deduplicated candidate dataset DOIs found outside References."""
    excluded = {str(d).strip().lower().rstrip(".") for d in exclude_dois if d}
    matches = list(_HEADING_RE.finditer(markdown or ""))
    ref_start = len(markdown or "")
    data_spans: list[tuple[int, int]] = []
    for idx, m in enumerate(matches):
        heading = m.group(2).strip()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(markdown)
        if _REF_HEADING.search(heading) and ref_start == len(markdown):
            ref_start = m.start()
        elif _DATA_HEADING.search(heading):
            data_spans.append((m.start(), end))

    found: list[str] = []
    seen: set[str] = set()

    def _add(raw_doi: str) -> None:
        doi = raw_doi.strip().rstrip(".").lower()
        if doi in excluded or doi in seen:
            return
        seen.add(doi)
        found.append(doi)

    # 1. Known data-repository prefixes anywhere before References (or in Data Availability even after References).
    body = (markdown or "")[:ref_start]
    for raw in _DOI_RE.findall(body):
        if raw.lower().startswith(DATASET_DOI_PREFIXES):
            _add(raw)

    # 2. Any DOI inside a Data Availability / Open Research section (even if placed after References).
    for start, end in data_spans:
        for raw in _DOI_RE.findall((markdown or "")[start:end]):
            _add(raw)

    return found
