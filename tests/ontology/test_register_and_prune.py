"""Registering remote ontologies from Project Settings; pruning stale caches."""

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.ontology import terminology
from apps.ontology.models import (
    AdHocOntologySource,
    OntologyRelease,
    OntologySnapshot,
    OntologyTerm,
)
from apps.projects.models import Project

SERVICE = {
    "gateway_url": "https://gw.example/api-gateway",
    "ols_apis": {"ebi": "https://ebi.example/api", "tib": "https://tib.example/api"},
    "default_ols": "tib",
}


@pytest.fixture
def config(monkeypatch):
    from apps.ontology import loaders

    cfg = {
        "terminology_service": SERVICE,
        "ontologies": [
            {
                "name": "envo",
                "prefix": "ENVO",
                "backend": "ols",
                "ols_id": "envo",
                "description": "Environment Ontology",
            },
            {
                "name": "elmo",
                "prefix": "ELMO",
                "url": "file:///elmo.obo",
                "description": "ELMO",
            },
        ],
    }
    monkeypatch.setattr(loaders, "_load_config", lambda: cfg)
    return cfg


@pytest.fixture
def ols(monkeypatch):
    """Fake OLS: /ontologies/<id> exists only for ids in the returned set."""
    served = {"pco"}

    def _get_json(url):
        ols_id = url.rstrip("/").rsplit("/", 1)[-1]
        if "/ontologies/" in url:
            if ols_id in served:
                return {"config": {"version": "2026-09-01", "title": ols_id}}
            raise terminology.TerminologyNotFound(url)
        raise terminology.TerminologyUnavailable(url)

    monkeypatch.setattr(terminology, "_get_json", _get_json)
    return served


@pytest.fixture
def owner(db):
    return get_user_model().objects.create_user("owner", password="pw")


@pytest.fixture
def project(owner):
    return Project.objects.create(name="Reg", created_by=owner)


def _register(client, project, **data):
    return client.post(
        reverse("project-register-ontology", args=[project.pk]), data, follow=True
    )


# ── Registration ─────────────────────────────────────────────────────────────


def test_register_ols_ontology_is_verified_and_pinned(
    client, owner, project, config, ols
):
    client.force_login(owner)
    response = _register(
        client, project, prefix="PCO", name="pco", backend="ols", service="ebi"
    )

    assert "served live by TS4NFDI" in response.content.decode()
    source = AdHocOntologySource.objects.get(prefix="PCO")
    assert (source.backend, source.ols_id, source.service, source.url) == (
        "ols",
        "pco",
        "ebi",
        "",
    )
    project.refresh_from_db()
    assert project.ontology_names == ["pco"]
    assert project.ontology_snapshot.source_versions["PCO"]["version"] == ("2026-09-01")
    event = AuditEvent.objects.get(action="ontology.source.registered")
    assert event.diff["backend"] == "ols" and event.diff["ols_id"] == "pco"


def test_register_ols_rejects_ontology_the_service_lacks(
    client, owner, project, config, ols
):
    client.force_login(owner)
    response = _register(client, project, prefix="XYZ", name="xyz", backend="ols")

    assert "is not served by the tib OLS service" in response.content.decode()
    assert not AdHocOntologySource.objects.exists()


def test_register_ols_treats_server_error_on_live_service_as_not_served(
    client, owner, project, config, monkeypatch
):
    def _get_json(url):
        if url.endswith("/ontologies?size=1"):
            return {"_embedded": {"ontologies": []}}
        raise terminology.TerminologyUnavailable("HTTP Error 500")

    monkeypatch.setattr(terminology, "_get_json", _get_json)
    client.force_login(owner)
    response = _register(client, project, prefix="XYZ", name="xyz", backend="ols")

    assert "is not served by the tib OLS service" in response.content.decode()


def test_register_ols_rejects_when_unreachable(
    client, owner, project, config, monkeypatch
):
    client.force_login(owner)
    response = _register(client, project, prefix="PCO", name="pco", backend="ols")

    assert "Could not reach the TS4NFDI service" in response.content.decode()
    assert not AdHocOntologySource.objects.exists()


def test_register_gateway_requires_database_and_iri_prefix(
    client, owner, project, config
):
    client.force_login(owner)
    bad = _register(client, project, prefix="GEMET", name="gemet", backend="gateway")
    assert "Gateway database" in bad.content.decode()

    _register(
        client,
        project,
        prefix="GEMET",
        name="gemet",
        backend="gateway",
        database="gemet",
        iri_prefix="http://www.eionet.europa.eu/gemet/concept/",
    )
    source = AdHocOntologySource.objects.get(prefix="GEMET")
    assert source.backend == "gateway" and source.database == "gemet"
    from apps.ontology.loaders import ontology_config

    assert ontology_config("gemet")["iri_prefix"].startswith("http://www.eionet")


def test_register_local_still_requires_url(client, owner, project, config):
    client.force_login(owner)
    response = _register(client, project, prefix="MYO", name="myo", backend="local")
    assert "valid http:// or https:// URL" in response.content.decode()


def test_settings_page_offers_register_another_ontology(client, owner, project, config):
    client.force_login(owner)
    html = client.get(reverse("project-settings", args=[project.pk])).content.decode()
    assert "Register another ontology" in html
    assert 'value="ols"' in html and '<option value="ebi"' in html


# ── Pruning ──────────────────────────────────────────────────────────────────


def _release(name, prefix, **extra):
    release = OntologyRelease.objects.create(
        name=name, prefix=prefix, source_url="x", status="ready", **extra
    )
    OntologyTerm.objects.create(
        release=release, prefix=prefix, curie=f"{prefix}:1", label="t"
    )
    return release


@pytest.fixture
def cache(project, config):
    """Pinned ENVO, unpinned ENVO, old + newest ELMO, a picks release."""
    pinned_envo = _release("envo", "ENVO")
    stale_envo = _release("envo", "ENVO")
    old_elmo = _release("elmo", "ELMO")
    new_elmo = _release("elmo", "ELMO")
    picks = _release("envo picks", "ENVO", source_kind="remote_picks", project=project)
    pinned = OntologySnapshot.objects.create(name="pinned")
    pinned.releases.add(pinned_envo)
    project.ontology_snapshot = pinned
    project.save(update_fields=["ontology_snapshot"])
    orphan = OntologySnapshot.objects.create(name="orphan")
    orphan.releases.add(stale_envo, old_elmo)
    return {
        "pinned_envo": pinned_envo,
        "stale_envo": stale_envo,
        "old_elmo": old_elmo,
        "new_elmo": new_elmo,
        "picks": picks,
        "pinned": pinned,
        "orphan": orphan,
    }


def test_plan_prune_keeps_pinned_newest_local_and_picks(cache):
    from apps.ontology.prune import plan_prune

    plan = plan_prune()

    assert plan.snapshots == [cache["orphan"]]
    assert set(plan.releases) == {cache["stale_envo"], cache["old_elmo"]}
    assert plan.term_count == 2


def test_prune_command_reports_by_default(cache, capsys):
    call_command("prune_ontology_releases")
    out = capsys.readouterr().out
    assert "Would delete 1 snapshot(s), 2 release(s)" in out
    assert OntologyRelease.objects.count() == 5


def test_prune_command_apply_deletes_and_audits(cache, owner):
    from apps.schemas.models import UpdateCheckRecord

    UpdateCheckRecord.objects.create(
        module_type="ontology", module_name="envo", current_version="etag"
    )
    with pytest.raises(CommandError, match="--actor"):
        call_command("prune_ontology_releases", "--apply")

    call_command("prune_ontology_releases", "--apply", "--actor", "owner")

    assert set(OntologyRelease.objects.all()) == {
        cache["pinned_envo"],
        cache["new_elmo"],
        cache["picks"],
    }
    assert list(OntologySnapshot.objects.all()) == [cache["pinned"]]
    assert not UpdateCheckRecord.objects.exists()
    event = AuditEvent.objects.get(action="ontology.cache.prune")
    assert event.diff["term_count"] == 2
    assert event.diff["update_checks"] == ["envo"]


# ── Auto-detecting schema prefixes ───────────────────────────────────────────


SCHEMA_YAML = """
id: https://example.org/s
name: s
prefixes:
  linkml: https://w3id.org/linkml/
  UO: http://purl.obolibrary.org/obo/UO_
  sosa: http://www.w3.org/ns/sosa/
  camo: https://w3id.org/camo/
default_range: string
classes:
  Thing:
    class_uri: camo:Thing
    slots: [unit]
slots:
  unit:
    exact_mappings: [UO:0000000, sosa:hasResult]
"""


@pytest.fixture
def discovery_ols(monkeypatch):
    """TIB serves UO (by preferredPrefix) and sosa (by base URI); camo is an
    unrelated ontology id on TIB that must not be picked up."""
    configs = {
        "tib": {
            "uo": {"preferredPrefix": "UO", "version": "2026-07-31", "title": "UO"},
            "sosa": {"baseUris": ["http://www.w3.org/ns/sosa/"], "title": "SOSA"},
            "camo": {"preferredPrefix": "CAMOX", "title": "Other camo"},
        },
        "ebi": {},
    }

    def _get_json(url):
        service = "tib" if "tib.example" in url else "ebi"
        ols_id = url.rstrip("/").rsplit("/", 1)[-1]
        if "/ontologies/" in url and ols_id in configs[service]:
            return {"config": configs[service][ols_id]}
        raise terminology.TerminologyNotFound(url)

    monkeypatch.setattr(terminology, "_get_json", _get_json)


@pytest.fixture
def schema_project(project, config):
    from apps.schemas.models import SchemaVersion

    project.active_schema = SchemaVersion.objects.create(
        version="9.9.9", linkml_yaml=SCHEMA_YAML
    )
    project.save()
    return project


def test_inference_reports_schema_spelling_and_namespace(schema_project):
    from apps.schemas.ontology_inference import infer_ontologies

    unresolved = {
        item["prefix"]: item
        for item in infer_ontologies(schema_project.active_schema)["unresolved"]
    }
    assert unresolved["uo"]["schema_prefix"] == "UO"
    assert unresolved["uo"]["namespace"] == "http://purl.obolibrary.org/obo/UO_"


def test_discover_requires_matching_prefix_or_namespace(config, discovery_ols):
    assert terminology.discover("UO")["service"] == "tib"
    assert terminology.discover("sosa", "http://www.w3.org/ns/sosa/")
    assert terminology.discover("sosa") is None
    assert terminology.discover("camo", "https://w3id.org/camo/") is None


def test_settings_save_registers_prefixes_ts4nfdi_serves(
    client, owner, schema_project, discovery_ols
):
    from apps.projects.models import ProjectMembership

    ProjectMembership.objects.create(project=schema_project, user=owner, role="admin")
    client.force_login(owner)
    response = client.post(
        reverse("project-settings", args=[schema_project.pk]),
        {
            "name": schema_project.name,
            "description": "",
            "active_schema": schema_project.active_schema.pk,
            "auto_infer_ontologies": "on",
        },
        follow=True,
    )

    html = response.content.decode()
    assert "Found on TS4NFDI and registered:" in html
    assert "UO (tib)" in html and "sosa (tib)" in html
    sources = {s.prefix: s for s in AdHocOntologySource.objects.all()}
    assert set(sources) == {"UO", "sosa"}
    assert sources["sosa"].iri_prefix == "http://www.w3.org/ns/sosa/"
    schema_project.refresh_from_db()
    assert {"uo", "sosa"} <= set(schema_project.ontology_names)
    assert "camo" not in schema_project.ontology_names
    events = AuditEvent.objects.filter(action="ontology.source.auto_registered")
    assert {e.diff["prefix"] for e in events} == {"UO", "sosa"}


def test_settings_save_skips_discovery_when_auto_infer_off(
    client, owner, schema_project, discovery_ols
):
    from apps.projects.models import ProjectMembership

    ProjectMembership.objects.create(project=schema_project, user=owner, role="admin")
    client.force_login(owner)
    client.post(
        reverse("project-settings", args=[schema_project.pk]),
        {
            "name": schema_project.name,
            "description": "",
            "active_schema": schema_project.active_schema.pk,
        },
    )
    assert not AdHocOntologySource.objects.exists()


@pytest.fixture
def active_schema(db):
    from apps.schemas.models import SchemaVersion

    return SchemaVersion.objects.create(
        version="9.9.9", linkml_yaml=SCHEMA_YAML, is_active=True
    )


def test_project_create_registers_prefixes_ts4nfdi_serves(
    client, owner, config, active_schema, discovery_ols
):
    client.force_login(owner)
    response = client.post(
        reverse("project-create"), {"name": "New", "description": ""}, follow=True
    )

    assert "Found on TS4NFDI and registered:" in response.content.decode()
    project = Project.objects.get(name="New")
    assert {"uo", "sosa"} <= set(project.ontology_names)
    assert project.ontology_load_requests.exists()
    assert set(AdHocOntologySource.objects.values_list("prefix", flat=True)) == {
        "UO",
        "sosa",
    }


def test_create_project_command_registers_prefixes(
    owner, config, active_schema, discovery_ols, capsys
):
    call_command("create_project", "Cmd", "--admin", "owner")

    assert "Registered UO from TS4NFDI (tib)." in capsys.readouterr().out
    assert {"uo", "sosa"} <= set(Project.objects.get(name="Cmd").ontology_names)
