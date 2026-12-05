"""Importing ecoskos releases: the contract, the upsert, and the command."""

import copy
import json
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction

from apps.audit.models import AuditEvent
from apps.ecoskos import contract, services
from apps.ecoskos.models import PrototypeConcept, VocabRelease

FIXTURES = Path(__file__).parent / "fixtures"
V1, V2 = FIXTURES / "loom-0.1.0.json", FIXTURES / "loom-0.2.0.json"
NS = contract.NAMESPACE


def run(*args):
    out = StringIO()
    call_command("import_ecoskos", *args, stdout=out)
    return out.getvalue()


def load(source, user, *, activate=False):
    return services.import_release(
        services.plan_import(str(source)), by=user, activate=activate
    )


def release_json(path=V2):
    return json.loads(path.read_text(encoding="utf-8"))


def problems_of(data):
    with pytest.raises(contract.ContractError) as caught:
        contract.parse(json.dumps(data).encode())
    return caught.value.problems


# --- the contract ---------------------------------------------------------------


def test_fixture_meets_the_contract():
    release = contract.parse(V2.read_bytes())
    assert release.version == "0.2.0"
    assert {c["status"] for c in release.concepts} == set(contract.STATUSES)


def test_deprecated_chain_resolves_to_upstream():
    by_iri = {c["iri"]: c for c in contract.parse(V2.read_bytes()).concepts}
    assert contract.resolve(NS + "0000004", by_iri) == [
        NS + "0000004",
        NS + "0000005",
        NS + "0000006",
        "https://example.org/upstream/0006",
    ]
    assert contract.resolve(NS + "0000007", by_iri) == [NS + "0000007"]


def test_malformed_file_lists_every_problem():
    with pytest.raises(contract.ContractError) as caught:
        contract.parse((FIXTURES / "loom-malformed.json").read_bytes())
    text = str(caught.value)
    assert "unknown top-level field(s): extra" in text
    assert "generated is not an ISO datetime" in text
    assert "ecoskos:0000001" in text and "'maybe'" in text
    assert "is not the expansion of ecoskos:0000002" in text


@pytest.mark.parametrize(
    "raw, expected",
    [
        (b"\xff\xfe", "not UTF-8 JSON"),
        (b"{not json", "not UTF-8 JSON"),
        (b"[]", "top level is not a JSON object"),
        (b'{"scheme": "x"}', "missing top-level field(s)"),
    ],
)
def test_unreadable_files(raw, expected):
    with pytest.raises(contract.ContractError) as caught:
        contract.parse(raw)
    assert expected in str(caught.value)


@pytest.mark.parametrize(
    "position, change, expected",
    [
        (0, {"id": "ecoskos:1"}, "id is not ecoskos:NNNNNNN"),
        (0, {"label": ""}, "label must be a non-empty string"),
        (0, {"alt_labels": "gap"}, "alt_labels must be a list"),
        (0, {"broader": ["not an iri"]}, "broader holds non-IRI"),
        (0, {"created": "January"}, "created is not an ISO date"),
        (0, {"deprecated": "no"}, "deprecated must be true or false"),
        (0, {"colour": "green"}, "unknown field(s): colour"),
        (0, {"replaced_by": NS + "0000002"}, "a proposed concept has no replaced_by"),
        (2, {"replaced_by": None}, "an accepted concept needs replaced_by"),
        (2, {"replaced_by": NS + "0000001"}, "replaced by an upstream IRI"),
        (3, {"replaced_by": None}, "replaced by another ecoskos concept"),
        (3, {"deprecated": False}, "deprecated is false"),
        (3, {"replaced_by": NS + "0000099"}, "names a concept not in the release"),
        (4, {"replaced_by": NS + "0000004"}, "replacement chain loops"),
        (0, {"deprecated": True}, "a proposed concept is not deprecated"),
    ],
)
def test_concept_problems(position, change, expected):
    data = release_json()
    data["concepts"][position].update(change)
    assert any(expected in problem for problem in problems_of(data))


def test_duplicate_concept():
    data = release_json()
    data["concepts"].append(copy.deepcopy(data["concepts"][0]))
    assert "ecoskos:0000001 appears more than once" in problems_of(data)


# --- importing ------------------------------------------------------------------


@pytest.mark.django_db
def test_import_stores_every_field(superuser):
    release = load(V2, superuser)
    assert release.concept_count == 8 and release.sha256 and not release.is_active
    concept = PrototypeConcept.objects.get(curie="ecoskos:0000003")
    source = next(c for c in release_json()["concepts"] if c["id"] == "ecoskos:0000003")
    for name in services.FIELDS:
        assert services._stored(concept, name) == source[name], name
    assert concept.first_seen_in == concept.last_seen_in == release
    event = AuditEvent.objects.get(action="ecoskos.import")
    assert event.diff["sha256"] == release.sha256 and event.actor == superuser


@pytest.mark.django_db
def test_upgrade_reports_changes_and_keeps_first_seen(superuser):
    first = load(V1, superuser)
    summary = services.plan_import(str(V2)).summary()
    assert summary["new"] == [("ecoskos:0000008", "proposed")]
    assert ("ecoskos:0000003", "submitted", "accepted") in summary["status_changed"]
    assert len(summary["status_changed"]) == 6
    assert summary["newly_deprecated"] == [
        "ecoskos:0000004",
        "ecoskos:0000005",
        "ecoskos:0000006",
    ]
    assert summary["newly_accepted"] == ["ecoskos:0000003", "ecoskos:0000006"]
    assert summary["unchanged"] == 1
    second = load(V2, superuser)
    audited = AuditEvent.objects.filter(action="ecoskos.import").first()
    assert audited.target_id == str(second.pk)
    assert len(audited.diff["status_changed"]) == 6
    concept = PrototypeConcept.objects.get(curie="ecoskos:0000004")
    assert concept.status == "deprecated"
    assert concept.replaced_by == NS + "0000005"
    assert concept.first_seen_in == first and concept.last_seen_in == second
    assert PrototypeConcept.objects.get(curie="ecoskos:0000008").first_seen_in == second


@pytest.mark.django_db
def test_reimport_is_idempotent(superuser):
    load(V1, superuser)
    load(V2, superuser)
    before = list(PrototypeConcept.objects.values())
    summary = services.plan_import(str(V2)).summary()
    assert summary["reimport"] and summary["unchanged"] == 8
    assert not (summary["new"] or summary["updated"] or summary["status_changed"])
    load(V2, superuser)
    assert list(PrototypeConcept.objects.values()) == before
    assert VocabRelease.objects.count() == 2


@pytest.mark.django_db
def test_missing_concept_fails_and_writes_nothing(superuser):
    load(V2, superuser)
    with pytest.raises(services.ReleaseError, match="never deleted: ecoskos:0000007"):
        services.plan_import(str(FIXTURES / "loom-0.3.0-missing.json"))
    assert VocabRelease.objects.count() == 1


@pytest.mark.django_db
def test_changed_file_under_same_version_is_refused(superuser, tmp_path):
    load(V2, superuser)
    data = release_json()
    data["concepts"][0]["label"] = "seed rain intensity"
    changed = tmp_path / "loom.json"
    changed.write_text(json.dumps(data))
    with pytest.raises(services.ReleaseError, match="needs a new version"):
        services.plan_import(str(changed))


@pytest.mark.django_db
def test_older_release_is_refused(superuser):
    load(V2, superuser)
    with pytest.raises(services.ReleaseError, match="older than 0.2.0"):
        services.plan_import(str(V1))


@pytest.mark.django_db
def test_activation_and_pin(superuser, settings):
    first = load(V1, superuser, activate=True)
    assert services.active_release() == first
    second = load(V2, superuser, activate=True)
    first.refresh_from_db()
    assert not first.is_active and services.active_release() == second
    settings.ECOSKOS_VERSION = "0.1.0"
    assert services.active_release() == first
    with pytest.raises(services.ReleaseError, match="pins 0.1.0"):
        services.check_activation("0.2.0")


@pytest.mark.django_db
def test_only_one_active_release(superuser):
    load(V1, superuser, activate=True)
    second = load(V2, superuser)
    second.is_active = True
    with pytest.raises(IntegrityError), transaction.atomic():
        second.save()


def test_read_source_refuses_missing_and_large_files(tmp_path, monkeypatch):
    with pytest.raises(services.ReleaseError, match="no file at"):
        services.read_source(str(tmp_path / "absent.json"))
    big = tmp_path / "big.json"
    big.write_bytes(b"x" * 11)
    monkeypatch.setattr(services, "MAX_BYTES", 10)
    with pytest.raises(services.ReleaseError, match="larger than"):
        services.read_source(str(big))


def test_read_source_fetches_urls(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size):
            return V2.read_bytes()

    seen = []

    def urlopen(request, timeout):
        seen.append(request.full_url)
        return Response()

    monkeypatch.setattr(services.urllib.request, "urlopen", urlopen)
    assert services.read_source("https://example.org/loom.json") == V2.read_bytes()
    assert seen == ["https://example.org/loom.json"]

    def offline(request, timeout):
        raise OSError("network unreachable")

    monkeypatch.setattr(services.urllib.request, "urlopen", offline)
    with pytest.raises(services.ReleaseError, match="could not fetch"):
        services.read_source("https://example.org/loom.json")


# --- the command ----------------------------------------------------------------


@pytest.mark.django_db
def test_command_dry_run_writes_nothing():
    output = run("--source", str(V2), "--dry-run", "--activate")
    assert "Dry run: nothing written" in output and "New: 8" in output
    assert "Would make 0.2.0 the active release" in output
    assert not VocabRelease.objects.exists()
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_command_imports_and_summarises(superuser):
    run("--source", str(V1), "--user", "admin")
    output = run("--source", str(V2), "--user", "admin", "--activate")
    assert "Status changed: 6" in output
    assert "ecoskos:0000003: submitted -> accepted" in output
    assert "Newly deprecated: 3" in output and "Newly accepted: 2" in output
    assert "Active release: 0.2.0" in output
    again = run("--source", str(V2), "--user", "admin")
    assert "already imported: same file" in again and "New: 0" in again


@pytest.mark.django_db
def test_command_errors(superuser):
    with pytest.raises(CommandError, match="--user is required"):
        run("--source", str(V2))
    with pytest.raises(CommandError, match="No user with username"):
        run("--source", str(V2), "--user", "nobody")
    with pytest.raises(CommandError, match="does not meet the ecoskos contract"):
        run("--source", str(FIXTURES / "loom-malformed.json"), "--dry-run")
    run("--source", str(V2), "--user", "admin")
    with pytest.raises(CommandError, match="never deleted"):
        run("--source", str(FIXTURES / "loom-0.3.0-missing.json"), "--user", "admin")


# --- the admin ------------------------------------------------------------------


@pytest.mark.django_db
def test_admin_is_read_only_and_filterable(client, superuser):
    load(V2, superuser)
    client.force_login(superuser)
    concepts = "/admin/ecoskos/prototypeconcept/"
    page = client.get(concepts, {"status": "deprecated"})
    assert page.status_code == 200
    assert "ecoskos:0000004" in page.text and "ecoskos:0000001" not in page.text
    page = client.get(concepts, {"target_ontology": "PATO"})
    assert "ecoskos:0000006" in page.text and "ecoskos:0000003" not in page.text
    assert client.get(concepts + "add/").status_code == 403
    concept = PrototypeConcept.objects.get(curie="ecoskos:0000001")
    detail = client.get(f"{concepts}{concept.pk}/change/")
    assert detail.status_code == 200 and 'name="_save"' not in detail.text
    assert client.post(f"{concepts}{concept.pk}/delete/").status_code == 403
    assert client.get("/admin/ecoskos/vocabrelease/").status_code == 200
