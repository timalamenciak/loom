"""Pass 0 deterministic helpers for EcoStudy: design preview and dataset DOIs.

`derive_study_design_preview` mirrors WARP's `warp-study-design/1` rule
(`scripts/appraisal_lib.py`) so the UI can show an instant read-only preview
while WARP's own `derive_studies.py` remains authoritative on assembly/export.

`extract_dataset_dois` finds candidate dataset DOIs (Dryad, Zenodo, Figshare,
OSF, EDI, PANGAEA, GBIF, DataONE, etc., or any DOI in a Data Availability
section) outside the reference list and excluding the paper's own DOI.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Iterable

_ISO_ym = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_ISO_ymd = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")

# Concise ecological context & examples for Pass 1 EcoStudy fields.
# Merged with the pinned WARP release's authoritative EcoStudy slot descriptions
# at runtime so UI tooltips never drift from the schema.
STUDY_FIELD_HELP: dict[str, dict[str, str]] = {
    "study_country": {
        "summary": "Country where the study took place, as worded in the paper.",
        "example": "Canada",
    },
    "study_state_or_province": {
        "summary": "State, province, territory, or sub-national region as worded in the paper.",
        "example": "Alberta (or central Alberta)",
    },
    "printed_coordinates": {
        "summary": "Geographic coordinates copied verbatim from the paper. Loom automatically converts DMS/decimal strings to WGS 84.",
        "example": "53° 25' N, 113° 29' W",
    },
    "study_period_start": {
        "summary": "Start of data collection (NOT publication year), in ISO format YYYY, YYYY-MM, or YYYY-MM-DD.",
        "example": "2007-06",
    },
    "study_period_end": {
        "summary": "End of data collection in ISO format YYYY, YYYY-MM, or YYYY-MM-DD. When both start and end include months, duration is auto-calculated.",
        "example": "2009-07",
    },
    "study_duration_months": {
        "summary": "Total data-collection span in months. Automatically calculated from start and end dates when months are given; override if the paper states a different active duration.",
        "example": "26 (June 2007 through July 2009)",
    },
    "study_temporal_note": {
        "summary": "Optional verbatim note for seasonal, intermittent, or staggered sampling schedules that two start/end dates cannot capture. Leave blank if start and end dates are sufficient.",
        "example": "Treated and seeded July 2007; vegetation sampled late July–early August 2008 and 2009; soil water measured June–August.",
    },
    "source_study_design": {
        "summary": "Only fill if the authors explicitly name a study design (e.g. 'randomized complete block', 'BACI'). Kept separate from Loom's derived design.",
        "example": "fully factorial randomized design",
    },
    "has_comparator": {
        "summary": "Was there a control, untreated, reference, or alternative-treatment comparison group?",
        "example": "yes (e.g. no-straw control plots or adjacent undisturbed grassland)",
    },
    "has_before_period": {
        "summary": "Were outcome measurements collected BEFORE the treatment, disturbance, or exposure occurred?",
        "example": "no (if sampling began only after seeding/treatment); yes (if pre-treatment baseline data were collected)",
    },
    "randomised": {
        "summary": "Were treatments or sampling locations assigned at random to sites, blocks, plots, or subjects?",
        "example": "yes (e.g. 'factorial random experimental subplots')",
    },
    "treatments_applied": {
        "summary": "Did the researchers or managers deliberately apply the intervention (yes = experimental), rather than observing an existing gradient or event (no = observational)?",
        "example": "yes (straw amendments and seeding applied by researchers)",
    },
    "units_lost": {
        "summary": "Attrition check (CEECAT): Were any sites, plots, subplots, or subjects dropped, discarded, or lost after the study started (e.g. due to erosion, contamination, mortality, or access loss)?",
        "example": "yes (e.g. 'several subplots at each site were discarded due to species contamination or erosion')",
    },
    "inferential_statistics": {
        "summary": "Did the authors use statistical tests or models (e.g. ANOVA, GLM, t-test, regression, mixed models) to evaluate effects?",
        "example": "yes (ANOVA with Tukey post-hoc, GLM, Pearson correlation)",
    },
    "sample_size_value": {
        "summary": "Total count of the primary experimental or sampling units (paired with the unit label on the right, e.g. plots, subplots, quadrats, transects, or sites).",
        "example": "114 (with unit 'subplots': 42 + 42 + 30)",
    },
    "sample_size_unit": {
        "summary": "Verbatim name of the sampling or experimental unit counted in Sample size.",
        "example": "subplots, quadrats, transects, plots, sites, cores",
    },
    "is_sampling_effort_reported": {
        "summary": "Did the paper report how much sampling effort occurred per unit (e.g. quadrat area, number of specimens/cores measured, survey duration, or visit frequency)? Distinct from randomisation.",
        "example": "yes (if plot dimensions, specimen/core counts, and survey frequency are stated)",
    },
    "sampling_effort_protocol": {
        "summary": "Short verbatim or summarized description of how sampling effort was measured per unit (area, number of specimens/cores, depth, frequency).",
        "example": "6–7 m² subplots with 50 cm buffer; up to 5 specimens measured and 3 excavated per subplot; 3 composited 10 cm soil cores per subplot.",
    },
    "dataset_dois": {
        "summary": "DOIs of archived open datasets (Dryad, Zenodo, Figshare, OSF, EDI, GBIF, etc.) — NOT the paper's own DOI or cited articles.",
        "example": "10.5061/dryad.xxxx",
    },
}


def compute_duration_months(start: str | None, end: str | None) -> float | None:
    """Calculate study duration in months when both ISO dates include month precision.

    - `YYYY-MM` to `YYYY-MM`: inclusive month span (e.g. 2007-06 to 2009-07 -> 26).
    - `YYYY-MM-DD` to `YYYY-MM-DD`: calendar days / 30.4375 rounded to 1 decimal.
    - Mixed `YYYY-MM` and `YYYY-MM-DD`: uses month precision inclusively.
    - Bare `YYYY` dates return None (too coarse to guess exact months).
    """
    if not start or not end:
        return None
    s, e = str(start).strip(), str(end).strip()
    m_sd, m_ed = _ISO_ymd.match(s), _ISO_ymd.match(e)
    if m_sd and m_ed:
        try:
            d1 = dt.date(int(m_sd.group(1)), int(m_sd.group(2)), int(m_sd.group(3)))
            d2 = dt.date(int(m_ed.group(1)), int(m_ed.group(2)), int(m_ed.group(3)))
        except ValueError:
            return None
        if d2 < d1:
            return None
        return round((d2 - d1).days / 30.4375, 1)
    m_sm = _ISO_ym.match(s) or m_sd
    m_em = _ISO_ym.match(e) or m_ed
    if m_sm and m_em:
        sy, sm = int(m_sm.group(1)), int(m_sm.group(2))
        ey, em = int(m_em.group(1)), int(m_em.group(2))
        months = (ey - sy) * 12 + (em - sm) + 1
        return float(months) if months >= 1 else None
    return None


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
