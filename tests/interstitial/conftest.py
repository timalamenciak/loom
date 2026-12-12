"""Shared fixtures for the WARP migration tests.

The pinned snapshot is a local, offline input (warp_snapshot.py). Tests that
need the real release skip, with the command that fixes it, when this
workstation has not acquired it.
"""
from __future__ import annotations

import pytest

from tests.warp.conftest import (  # noqa: F401  (shared fixtures)
    warp_release,
    warp_schema,
)

# Approved WARP 0.7.0 release with all seven predicate groups (cost, criteria,
# implementation, recommendation, tolerance moved to parked extensions in 0.8.1).
WARP_070_COMMIT = "711ae33e5c21d1d47b9309d2fa74e99a6fb7dfda"


@pytest.fixture(scope="session")
def warp_070_release():
    from apps.warp.core import warp_snapshot

    try:
        return warp_snapshot.load(commit=WARP_070_COMMIT)
    except warp_snapshot.SnapshotError as exc:
        pytest.skip(f"WARP 0.7.0 snapshot unavailable ({exc})")


@pytest.fixture(scope="session")
def warp_070_schema(warp_070_release):
    from apps.warp.core import warp_adapter

    return warp_adapter.open_schema(warp_070_release)


@pytest.fixture(autouse=True)
def _workstation_paths_out_of_the_way(monkeypatch):
    """Keep this workstation's own paths out of every test.

    The path overrides are resolved before the configured defaults, so a
    developer who has $WARP_CHECKOUT set would otherwise have their real WARP
    checkout read in place of the tmp_path repository a test just built, and
    $INTERSTITIAL_DATA_DIR would move the store out from under the web tests.
    A test that wants one of these set does it itself.
    """
    for name in ("WARP_CHECKOUT", "WARP_CONFIG_DIR", "CAMO_REPO",
                 "INTERSTITIAL_DATA_DIR", "INTERSTITIAL_CACHE_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session")
def spacy_parser():
    """The real dependency parser, skipped where it is not installed.

    Session-scoped because loading the pipeline takes seconds and analysing a
    sentence takes milliseconds. The tests that use it are about this
    workstation's actual parser; everything else in the linguistic layer is
    tested against `warp_fixtures.FixtureParser`, which needs no install.
    """
    from apps.interstitial.engine import corpus_parse
    parser = corpus_parse.make_parser()
    try:
        parser.provenance()
    except corpus_parse.ParserUnavailable as exc:
        pytest.skip(str(exc))
    return parser


# Tests that run WARP's own scripts in the worker process, load docling or a
# spaCy model, or fit whole papers: seconds to half a minute each, about ten
# minutes together. Marked `slow` here rather than in each file, so Loom's
# default `pytest` stays quick; `pytest -m slow` runs them.
SLOW_MODULES = {"test_warp_web.py", "test_warp_export.py"}
SLOW_TESTS = {
    "test_corpus_export.py::test_an_annotated_paper_exports_its_structured_representation",
    "test_corpus_parse.py::test_the_real_parser_reports_its_model_and_label_scheme",
    "test_warp_judge.py::test_the_annotate_job_judges_the_fits_it_made",
    "test_warp_validate.py::test_criteria_verdict_is_required",
    "test_warp_validate.py::test_source_fidelity",
    "test_warp_validate.py::test_full_validation_of_a_fragment",
}


def pytest_collection_modifyitems(config, items):
    for item in items:
        path = item.nodeid.split("tests/interstitial/", 1)[-1]
        if path.split("::", 1)[0] in SLOW_MODULES or path in SLOW_TESTS:
            item.add_marker(pytest.mark.slow)
