"""The model-facing steps of the interstitial workflow that are not WARP's.

`Pipeline` converts a PDF (docling, with the chosen heading mode), looks the
article up in Crossref, and extracts findings for one predicate group
(`warp_extract`). `make_caller` builds the model client a profile names.
"""
from __future__ import annotations

import os
from pathlib import Path

from apps.interstitial.engine import corpus, model_support, source_lookup
from apps.interstitial.engine.extract_findings import (
    HEADING_MODES,
    conversion_path,
    convert_pdf,
    document_title,
    section_depths,
    section_overview,
    split_sections,
)

# Where section nesting comes from, as the interface offers it. docling's PDF
# pipeline ranks no heading, so without one of these every section is level 1
# and a subsection can only be guessed at from its wording.
CONVERSIONS = {
    "docling+font": "Docling hierarchy, then font post-pass",
    "docling": "Docling heading hierarchy (bookmarks, numbering, style)",
    "font": "Font post-pass (type size and face)",
    "flat": "Flat \u2014 one level (docling default)",
}
DEFAULT_CONVERSION = "docling+font"
assert set(CONVERSIONS) == set(HEADING_MODES)


def conversion_cache(directory: Path, conversion: str) -> Path:
    """Where one mode's conversion is cached for an uploaded paper.

    The same per-mode naming the command line uses, so `flat` keeps the original
    name and a paper converted before this choice existed is not converted again.
    """
    return conversion_path(directory / "article.docling.md", conversion)


def make_caller(profile, step, api_key=None):
    """`api_key`, when given, is used as is; otherwise the key is read from the
    profile's `api_key_env`. A host keeps keys out of the profile, which is
    copied into jobs and paper state."""
    backend = profile.get("backend", "ollama")
    key_env = profile.get("api_key_env")
    key = api_key or (os.environ.get(key_env, "") if key_env else "")
    if key_env and not key:
        raise ValueError(f"Set {key_env} before using this model.")
    options = dict(model=profile["model"],
                   max_tokens=profile.get(step + "_max_tokens", 64000 if step == "extract" else 32000),
                   structured=profile.get("structured", True),
                   temperature=profile.get("temperature", 0), verbose=False)
    if backend == "anthropic":
        import anthropic
        client = anthropic.Anthropic(api_key=key or os.environ.get("ANTHROPIC_API_KEY"),
                                     timeout=profile.get("timeout", 2700), max_retries=0)
        return model_support.ModelCaller(client, effort=profile.get("effort", "high"), **options)
    from openai import OpenAI
    client = OpenAI(base_url=profile["base_url"], api_key=key or "ollama",
                    timeout=profile.get("timeout", 2700), max_retries=0)
    return model_support.OpenAICompatCaller(client, backend=backend,
                                     thinking=profile.get("thinking", False), **options)


def lookup_source(directory, markdown, sections):
    """The bibliographic pass, with a failure that costs nothing already paid for.

    Crossref being unreachable must not fail a conversion, which is the slow
    step, so an outage becomes a warning on the record rather than an error on
    the job. The lookups are cached on disk, so calling this again after the
    conversion is a disk read.
    """
    try:
        return source_lookup.bibliographic(directory, markdown, sections)
    except Exception as exc:
        return {"version": source_lookup.VERSION, "record": {}, "provenance": {}, "article": {},
                "crossref": {"matched_on": None, "record": {}, "retrievals": []},
                "warnings": [f"Crossref lookup failed: {exc}"]}


class Pipeline:
    def convert(self, directory, progress, conversion=DEFAULT_CONVERSION):
        """Convert the PDF and report its sections, before any model is chosen.

        Conversion is the slowest step and has nothing to do with extraction, so
        it runs on upload. Its point here is the section list: the reviewer picks
        what to synthesize from the article's own headings, which cannot be known
        until docling has read it. `conversion` decides where heading levels come
        from, and is recorded as `converted_with` so a later change to the
        dropdown is visibly not yet applied.
        """
        progress(f"Converting the PDF, heading levels from {conversion} "
                 "(the first conversion can take several minutes).")
        markdown = convert_pdf(directory / "article.pdf",
                               conversion_cache(directory, conversion),
                               heading_levels=conversion)
        # The canonical text of the corpus: the same characters every offset in
        # the parallel corpus is measured against, written once, here, where the
        # conversion that produced them is known.
        corpus.write_canonical(directory, markdown)
        sections = split_sections(markdown)
        depths = section_depths(markdown)
        progress("Looking the article up in Crossref.")
        source = lookup_source(directory, markdown, sections)
        citation = (source_lookup.citation(source["record"]) or document_title(sections)
                    or "Uploaded article")
        return {"citation": citation, "converted_with": conversion,
                "source_document": source,
                "sections": section_overview(sections, depths)}

    def extract_warp(self, directory, profile, progress, include=None, conversion="flat", *,
                     predicate_group, schema=None, prompts=None, caller=None):
        """The WARP path's extraction (warp_mode_prompts.md, stage extract).

        The conversion cache and Crossref lookup of `convert`; the findings come from the shared `warp_extract.run`, so the command line
        produces the same records. The reviewer's section choice is the scope:
        nothing is excluded after extraction.

        `caller` is the host's model client. A host that keeps keys out of
        profiles (Loom's LLM endpoints) must pass it: a caller made here from
        the profile alone has no stored key.
        """
        from apps.interstitial.engine import warp_extract
        markdown = convert_pdf(directory / "article.pdf",
                               conversion_cache(directory, conversion),
                               heading_levels=conversion)
        corpus.write_canonical(directory, markdown)
        sections = split_sections(markdown)
        depths = section_depths(markdown)
        citation = document_title(sections) or "Uploaded article"
        caller = caller or make_caller(profile, "extract")
        progress("Extracting findings with " + profile["model"] + ".")
        result = warp_extract.run(caller, markdown, sections, depths, include, citation,
                                  label=directory.name, conversion=conversion, progress=progress,
                                  predicate_group=predicate_group, schema=schema, prompts=prompts)
        source = lookup_source(directory, markdown, sections)
        result["extraction"]["model"] = profile
        return {**result, "source_document": source,
                "citation": source_lookup.citation(source["record"]) or citation}

