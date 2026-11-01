"""TS4NFDI-served ontologies: remote search, picks, validation, snapshots."""

import hashlib
import urllib.parse
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.http import QueryDict

from apps.ontology import adhoc, terminology
from apps.ontology.models import OntologyRelease, OntologySnapshot, OntologyTerm

ENVO = {
    "name": "envo",
    "prefix": "ENVO",
    "backend": "ols",
    "ols_id": "envo",
    "service": "ebi",
}
AGROVOC = {
    "name": "agrovoc",
    "prefix": "AGROVOC",
    "backend": "gateway",
    "database": "agrovoc",
    "iri_prefix": "http://aims.fao.org/aos/agrovoc/",
}
SERVICE = {
    "gateway_url": "https://gw.example/api-gateway",
    "ols_apis": {"ebi": "https://ebi.example/api", "tib": "https://tib.example/api"},
    "default_ols": "tib",
}

BURN = {
    "iri": "http://purl.obolibrary.org/obo/ENVO_03000122",
    "obo_id": "ENVO:03000122",
    "label": "planned burn",
    "description": ["A deliberately executed burn.", "Longer note."],
    "synonym": ["prescribed burn"],
}


@pytest.fixture
def remote_config(monkeypatch):
    """Config with one OLS and one gateway ontology, plus ELMO kept local."""
    from apps.ontology import loaders

    cfg = {
        "terminology_service": SERVICE,
        "ontologies": [
            ENVO,
            AGROVOC,
            {"name": "elmo", "prefix": "ELMO", "url": "file:///elmo.obo"},
        ],
    }
    monkeypatch.setattr(loaders, "_load_config", lambda: cfg)
    return cfg


@pytest.fixture
def responses(monkeypatch):
    """Route terminology._get_json by URL path; records requested URLs."""
    routes = {}
    calls = []

    def _get_json(url):
        calls.append(url)
        parsed = urllib.parse.urlparse(url)
        for path, payload in routes.items():
            if parsed.path.endswith(path):
                if isinstance(payload, Exception):
                    raise payload
                return payload(parsed) if callable(payload) else payload
        raise terminology.TerminologyUnavailable(url)

    monkeypatch.setattr(terminology, "_get_json", _get_json)
    return routes, calls


@pytest.fixture
def project(db):
    from apps.projects.models import Project

    user = get_user_model().objects.create(username="ts_user")
    return Project.objects.create(name="TS Project", created_by=user)


# ── Client ───────────────────────────────────────────────────────────────────


def test_ols_search_restricts_ontology_and_branch(remote_config, responses):
    routes, calls = responses
    routes["/select"] = {
        "response": {"docs": [BURN, {**BURN, "obo_id": "ENVO:1", "is_obsolete": True}]}
    }

    results = terminology.search(
        "burn", {**ENVO, "root_terms": ["ENVO:01001170"]}, limit=5
    )

    assert results == [
        {
            "curie": "ENVO:03000122",
            "prefix": "ENVO",
            "label": "planned burn",
            "definition": "A deliberately executed burn.",
            "synonyms": ["prescribed burn"],
            "iri": BURN["iri"],
            "source": "ts4nfdi",
            "service": "ebi",
        }
    ]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]).query)
    assert calls[0].startswith("https://ebi.example/api/select?")
    assert query["ontology"] == ["envo"]
    assert query["allChildrenOf"] == ["http://purl.obolibrary.org/obo/ENVO_01001170"]


def test_gateway_search_filters_by_iri_prefix(remote_config, responses):
    routes, calls = responses
    routes["/search"] = [
        {
            "iri": "http://aims.fao.org/aos/agrovoc/c_3366",
            "label": "grasslands",
            "descriptions": ["Herbaceous vegetation"],
            "synonyms": [],
        },
        {"iri": "http://other.example/x", "label": "grassland elsewhere"},
    ]

    results = terminology.search("grassland", AGROVOC)

    assert [r["curie"] for r in results] == ["AGROVOC:c_3366"]
    assert results[0]["service"] == "gateway"
    assert "database=agrovoc" in calls[0]


def test_unreachable_is_distinct_from_no_results(remote_config, responses):
    routes, _ = responses
    routes["/select"] = {"response": {"docs": []}}
    assert terminology.search("nothing", ENVO) == []

    routes["/select"] = terminology.TerminologyUnavailable("down")
    with pytest.raises(terminology.TerminologyUnavailable):
        terminology.search("other", ENVO)


def test_results_are_cached(remote_config, responses):
    routes, calls = responses
    routes["/select"] = {"response": {"docs": [BURN]}}
    terminology.search("burn", ENVO)
    terminology.search("BURN", ENVO)
    assert len(calls) == 1


def test_lookup_and_version(remote_config, responses):
    routes, _ = responses
    routes["/search"] = {"response": {"docs": [BURN]}}
    routes["/ontologies/envo"] = {"config": {"version": "2026-10-23"}}

    assert terminology.lookup("ENVO:03000122", ENVO)["label"] == "planned burn"
    assert terminology.lookup("ENVO:00000001", ENVO) is None
    assert terminology.ontology_version(ENVO) == "2026-10-23"
    assert terminology.ontology_version(AGROVOC) == "unversioned"


# ── Search dispatch ──────────────────────────────────────────────────────────


def test_search_sources_merges_local_and_remote(remote_config, responses, db):
    from apps.ontology.services import search_sources

    release = OntologyRelease.objects.create(
        name="elmo", prefix="ELMO", source_url="x", status="ready"
    )
    snapshot = OntologySnapshot.objects.create(name="s")
    snapshot.releases.add(release)
    OntologyTerm.objects.create(
        release=release, prefix="ELMO", curie="ELMO:1", label="burn regime"
    )
    routes, _ = responses
    routes["/select"] = {"response": {"docs": [BURN]}}

    results, unavailable = search_sources(
        "burn", prefixes=["ELMO", "ENVO"], snapshot=snapshot
    )

    assert [r["curie"] for r in results] == ["ELMO:1", "ENVO:03000122"]
    assert not unavailable

    routes["/select"] = terminology.TerminologyUnavailable("down")
    terminology._cache.clear()
    results, unavailable = search_sources(
        "burn", prefixes=["ELMO", "ENVO"], snapshot=snapshot
    )
    assert [r["curie"] for r in results] == ["ELMO:1"]
    assert unavailable


# ── Picks ────────────────────────────────────────────────────────────────────


def test_remote_pick_uses_authoritative_label_and_version(
    remote_config, responses, project
):
    routes, _ = responses
    routes["/search"] = {"response": {"docs": [BURN]}}
    routes["/ontologies/envo"] = {"config": {"version": "2026-10-23"}}
    post = QueryDict(mutable=True)
    post["entity_term_term_label"] = "spoofed label"
    data = {"entity_term": "ENVO:03000122", "applied_to": [{"entity_term": "x"}]}

    adhoc.resolve_picked_curies_in_data(project, data, post)

    term = OntologyTerm.objects.get(curie="ENVO:03000122")
    assert term.label == "planned burn"
    assert term.source_version == "2026-10-23"
    assert term.iri == BURN["iri"]
    assert term.release.source_kind == OntologyRelease.SOURCE_KIND_REMOTE_PICKS
    assert term.release.project == project


def test_remote_pick_falls_back_to_hint_when_unreachable(remote_config, project):
    post = QueryDict(mutable=True)
    post["applied_to_term_label"] = "planned burn"
    data = {"applied_to": ["ENVO:03000122", "ELMO:1", "free text"]}

    adhoc.resolve_picked_curies_in_data(project, data, post)

    term = OntologyTerm.objects.get(curie="ENVO:03000122")
    assert term.label == "planned burn"
    assert term.source_version == "unverified"
    # Local and free-text values are never persisted as picks.
    assert OntologyTerm.objects.count() == 1


def test_remote_pick_skipped_without_label(remote_config, project):
    adhoc.resolve_picked_curies_in_data(
        project, {"entity_term": "ENVO:03000122"}, QueryDict()
    )
    assert not OntologyTerm.objects.exists()


def test_picks_fingerprint_is_stable_and_tracks_additions(remote_config, project):
    empty = adhoc.picks_fingerprint(project)
    assert empty == hashlib.sha256(b"").hexdigest()
    adhoc.get_or_create_remote_term(project, "ENVO:1", ENVO, hint_label="a")
    first = adhoc.picks_fingerprint(project)
    assert first == adhoc.picks_fingerprint(project)
    adhoc.get_or_create_remote_term(project, "ENVO:2", ENVO, hint_label="b")
    assert adhoc.picks_fingerprint(project) != first


# ── Validation ───────────────────────────────────────────────────────────────


def _spec(prefixes):
    return [
        {
            "id": "all",
            "slots": [
                {
                    "name": "entity_term",
                    "widget": "ontology_autocomplete",
                    "ontology_prefixes": prefixes,
                }
            ],
        }
    ]


def test_validation_checks_remote_terms_against_service(remote_config, responses, db):
    from apps.ontology.validation import add_ontology_errors
    from apps.schemas.input_binding import BindingResult

    snapshot = OntologySnapshot.objects.create(name="s")
    routes, _ = responses
    routes["/search"] = {"response": {"docs": [BURN]}}

    found = BindingResult(data={"entity_term": "ENVO:03000122"})
    add_ontology_errors(found, _spec(["ENVO"]), snapshot)
    assert found.is_valid

    missing = BindingResult(data={"entity_term": "ENVO:00000001"})
    add_ontology_errors(missing, _spec(["ENVO"]), snapshot)
    assert "entity_term" in missing.errors

    wrong_route = BindingResult(data={"entity_term": "ENVO:03000122"})
    add_ontology_errors(wrong_route, _spec(["ELMO"]), snapshot)
    assert "entity_term" in wrong_route.errors


def test_validation_accepts_remote_terms_when_unreachable(remote_config, db):
    from apps.ontology.validation import add_ontology_errors
    from apps.schemas.input_binding import BindingResult

    snapshot = OntologySnapshot.objects.create(name="s")
    binding = BindingResult(data={"entity_term": "ENVO:00000001"})
    add_ontology_errors(binding, _spec(["ENVO"]), snapshot)
    assert binding.is_valid


# ── Snapshots and load requests ──────────────────────────────────────────────


def test_compose_snapshot_pins_remote_version(remote_config, responses, db):
    from apps.ontology.project_service import compose_snapshot

    routes, _ = responses
    routes["/ontologies/envo"] = {"config": {"version": "2026-10-23"}}
    elmo = OntologyRelease.objects.create(
        name="elmo",
        prefix="ELMO",
        source_url="x",
        source_sha256="e" * 64,
        status="ready",
    )

    snapshot = compose_snapshot(["envo", "elmo"])

    assert list(snapshot.releases.all()) == [elmo]
    assert snapshot.source_versions["ENVO"]["version"] == "2026-10-23"
    assert snapshot.source_versions["ENVO"]["service"] == "ebi"
    manifest = f"ELMO:{'e' * 64}\nENVO:remote:ebi:2026-10-23"
    assert snapshot.manifest_sha256 == hashlib.sha256(manifest.encode()).hexdigest()

    routes["/ontologies/envo"] = {"config": {"version": "2026-11-30"}}
    terminology._cache.clear()
    assert compose_snapshot(["envo", "elmo"]).pk != snapshot.pk


def test_project_request_completes_remote_without_download(
    remote_config, responses, project
):
    from apps.ontology.project_service import (
        project_ontology_status,
        request_project_ontologies,
    )

    routes, _ = responses
    routes["/ontologies/envo"] = {"config": {"version": "2026-10-23"}}
    project.ontology_names = ["envo"]
    project.save(update_fields=["ontology_names"])

    request = request_project_ontologies(project, project.created_by, ["envo"])

    assert request.status == "complete"
    project.refresh_from_db()
    assert project.ontology_snapshot.source_versions["ENVO"]["version"] == (
        "2026-10-23"
    )
    [row] = project_ontology_status(project)
    assert row["status"] == "complete"
    assert row["remote"] == {"service": "ebi", "version": "2026-10-23"}


def test_load_ontology_refuses_remote_entries(remote_config, db):
    from apps.ontology.loaders import RemoteOntology, load_ontology_release

    with pytest.raises(RemoteOntology):
        load_ontology_release("envo")


# ── SKOS loader (local backend) ──────────────────────────────────────────────

SKOS_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "mini-vocab.ttl"


def _skos_entry(**extra):
    return {
        "name": "lv",
        "prefix": "LV",
        "backend": "local",
        "format": "skos",
        "url": str(SKOS_FIXTURE),
        **extra,
    }


def test_skos_loader_indexes_concepts(monkeypatch, db):
    from apps.ontology import loaders

    monkeypatch.setattr(loaders, "ontology_config", lambda name: _skos_entry())
    release, count = loaders.load_ontology_release("lv")

    assert release.status == "ready"
    assert count == 5
    action = release.terms.get(curie="LV:0001")
    assert action.label == "restoration action"
    assert action.definition.startswith("A deliberate intervention")
    assert action.iri == "https://w3id.org/loom-vocab/0001"
    assert release.terms.get(curie="LV:0002").synonyms == ["overseeding"]
    assert release.terms.get(curie="LV:0004").obsolete


def test_skos_loader_scopes_to_narrower_branch(monkeypatch, db):
    from apps.ontology import loaders

    entry = _skos_entry(root_terms=["LV:0001"], include_descendants=True)
    monkeypatch.setattr(loaders, "ontology_config", lambda name: entry)
    release, _ = loaders.load_ontology_release("lv")

    assert sorted(release.terms.values_list("curie", flat=True)) == [
        "LV:0001",
        "LV:0002",
        "LV:0003",
    ]


def test_skos_loader_requires_a_namespace(monkeypatch, db):
    from apps.ontology import loaders

    monkeypatch.setattr(
        loaders, "ontology_config", lambda name: _skos_entry(prefix="NOPE")
    )
    with pytest.raises(ValueError, match="iri_prefix"):
        loaders.load_ontology_release("lv")


def test_gateway_lookup_needs_a_label(remote_config, responses):
    routes, calls = responses
    routes["/search"] = [
        {"iri": "http://aims.fao.org/aos/agrovoc/c_3366", "label": "grasslands"}
    ]

    with pytest.raises(terminology.TerminologyUnavailable):
        terminology.lookup("AGROVOC:c_3366", AGROVOC)
    found = terminology.lookup("AGROVOC:c_3366", AGROVOC, label="grasslands")
    assert found["label"] == "grasslands"
    assert "query=grasslands" in calls[-1]


def test_manage_reload_of_now_remote_release_is_not_a_failure(
    remote_config, client, db
):
    from django.urls import reverse

    staff = get_user_model().objects.create_user("staff", password="pw", is_staff=True)
    client.force_login(staff)
    release = OntologyRelease.objects.create(
        name="envo", prefix="ENVO", source_url="x", status="ready"
    )

    client.post(reverse("ontology-manage-reload", args=[release.pk]))

    release.refresh_from_db()
    assert release.status == "ready"
