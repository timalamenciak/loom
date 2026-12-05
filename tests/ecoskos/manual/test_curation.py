"""Curators' review of gap flags: clusters, the four actions across several
statements, term requests (issues and the export fallback), and undo."""

from __future__ import annotations

import json
import shlex

import pytest
from django.urls import reverse

from apps.annotation import checking, services
from apps.annotation.models import Statement
from apps.audit.models import AuditEvent
from apps.ecoskos import clusters, curation, requests
from apps.ecoskos.models import ClusterAction, GapCluster, GapFlag, TermRequest
from apps.projects.models import Document
from apps.warp.core import gap_text
from tests.annotation.conftest import assign, span

pytestmark = pytest.mark.django_db

TEMPLATE = "attribute_of_population"
QUALITY = f"template:{TEMPLATE}.attribute"
TAXON = f"template:{TEMPLATE}.taxon"
POA = "NCBITaxon:9000002"


def node_data(attribute, taxon=POA):
    return {
        "name": "grass biomass",
        "entity_term": POA,
        "definition__template": TEMPLATE,
        "definition__fillers__0__var": "attribute",
        "definition__fillers__0__value": attribute,
        "definition__fillers__1__var": "taxon",
        "definition__fillers__1__value": taxon,
    }


def flagged(aset, user, phrase, target=QUALITY):
    """A flag on a node's attribute, and a statement that uses the node."""
    services.select_term(aset, user, {"id": POA, "label": "Poa"})
    flag = services.flag_gap(aset, user, {"target": target, "phrase": phrase})
    node = services.create_node(
        aset, user, node_data(flag.placeholder), [span(aset, user, "grass biomass").pk]
    )
    cause = services.create_node(
        aset, user, {"name": "nitrogen addition", "entity_term": POA}
    )
    statement = services.create_statement(
        aset,
        user,
        "causal",
        {"subject": cause.handle, "predicate": "causes", "object": node.handle},
        [span(aset, user, "grass biomass").pk],
    )
    flag.refresh_from_db()
    return flag, node, statement


@pytest.fixture
def two_papers(project, document, people, aset):
    """The same gap in two documents, worded differently, three statements."""
    other = Document.objects.create(
        project=project,
        source=Document.SOURCE_RIS_IMPORT,
        title="Grass after fire",
        abstract="Fire reduced grass biomass.",
    )
    bert_set = services.open_set(assign(project, other, people, "bert"), people["bert"])
    made = [
        flagged(aset, people["annie"], "grass biomass"),
        flagged(aset, people["annie"], "Grass-biomasses"),
        flagged(bert_set, people["bert"], "grass  biomass."),
    ]
    clusters.recluster(project)
    return made


def fillers_of(node):
    node.refresh_from_db()
    return {f["var"]: f["value"] for f in (node.definition or {}).get("fillers") or []}


# ── clusters ─────────────────────────────────────────────────────────────────


def test_normalize_lowercases_lemmatizes_and_strips():
    assert clusters.normalize(" Grass-Biomasses. ") == "grass biomass"
    assert clusters.normalize("shrub   covers") == "shrub cover"
    assert clusters.normalize("…") == ""
    assert clusters.slot_kind(
        {"needs": "class", "allowed_prefixes": ["PATO", "OBA"]}
    ) == ("class:OBA|PATO")
    assert clusters.describe_kind("class:OBA|PATO") == "a class from OBA or PATO"


def test_without_spacy_the_plural_rule_normalizes_alike(monkeypatch):
    # CI installs no `nlp` extra: the fixtures' phrases must cluster without it.
    monkeypatch.setattr(clusters, "_nlp", lambda: None)
    for phrase in ("grass biomass", "Grass-biomasses", "grass  biomass."):
        assert clusters.normalize(phrase) == "grass biomass"
    assert clusters.normalize("shrub covers bushes boxes") == "shrub cover bush box"


def test_flags_cluster_by_slot_type_and_phrase(project, two_papers, aset, people):
    (one, _, _), (two, _, _), (three, _, _) = two_papers
    cluster = GapCluster.objects.get(project=project)
    assert set(cluster.flags.values_list("key", flat=True)) == {
        one.key,
        two.key,
        three.key,
    }
    assert cluster.phrase_key == "grass biomass" and cluster.slot_kind.startswith(
        "class:"
    )
    # Same words, another kind of slot: another cluster.
    services.flag_gap(
        aset, people["annie"], {"target": TAXON, "phrase": "grass biomass"}
    )
    clusters.recluster(project)
    assert GapCluster.objects.filter(project=project).count() == 2
    rows = clusters.queue(project)
    assert {r["documents"] for r in rows} == {2, 1}


def test_merge_and_split_by_hand_and_undo(project, two_papers, aset, people):
    curator = people["owner"]
    (one, _, _), _, _ = two_papers
    grass = GapCluster.objects.get(project=project)
    services.flag_gap(
        aset, people["annie"], {"target": QUALITY, "phrase": "herbage mass"}
    )
    clusters.recluster(project)
    herbage = GapCluster.objects.get(phrase_key="herbage mass")
    merge = clusters.merge(grass, [herbage], curator)
    herbage.refresh_from_db()
    assert grass.flags.count() == 4 and herbage.status == "merged"
    clusters.recluster(project)  # a manual cluster keeps its flags
    assert grass.flags.count() == 4
    made = clusters.split(grass, [one.key], curator)
    assert list(made.flags.values_list("key", flat=True)) == [one.key]
    with pytest.raises(ValueError):
        clusters.split(grass, list(grass.flags.values_list("key", flat=True)), curator)
    with pytest.raises(curation.Refused):  # the later split is undone first
        curation.revert(merge, curator)
    curation.revert(ClusterAction.objects.get(action="split"), curator)
    assert not GapCluster.objects.filter(pk=made.pk).exists()
    curation.revert(merge, curator)
    herbage.refresh_from_db()
    assert herbage.status == "open" and herbage.flags.count() == 1
    assert AuditEvent.objects.filter(action="gap.cluster.revert").count() == 2


def test_threshold_priority_and_overrides(project, two_papers, settings, people):
    cluster = GapCluster.objects.get(project=project)
    settings.ECOSKOS_MINT_THRESHOLD = 3
    assert not clusters.is_ready(cluster)
    assert clusters.queue(project, ready="ready") == []
    assert len(clusters.queue(project, ready="waiting")) == 1
    clusters.mark(cluster, people["owner"], priority=True)
    assert clusters.is_ready(cluster)
    assert [r["cluster"] for r in clusters.queue(project, ready="priority")] == [
        cluster
    ]
    clusters.mark(cluster, people["owner"], priority=False, ready=True)
    assert clusters.is_ready(cluster)
    settings.ECOSKOS_MINT_THRESHOLD = 2
    clusters.mark(cluster, people["owner"], ready=False)
    assert not clusters.is_ready(cluster)
    clusters.mark(cluster, people["owner"], ready=None)
    assert clusters.is_ready(cluster)  # two documents
    assert clusters.queue(project, origin="model") == []
    assert len(clusters.queue(project, origin="annotator", kind=cluster.slot_kind)) == 1
    other = Document.objects.get(title="Grass after fire")
    assert clusters.queue(project, documents_in=[other.pk])[0]["documents"] == 2


# ── the actions ──────────────────────────────────────────────────────────────


def test_map_grounds_every_flagged_slot_and_undoes(project, two_papers, people):
    curator = people["owner"]
    cluster = GapCluster.objects.get(project=project)
    with pytest.raises(curation.Refused):
        curation.map_to_term(cluster, curator, "ENVO:9000004", "dune")  # wrong ontology
    action = curation.map_to_term(cluster, curator, "PATO:9100001", "biomass", "ols")
    for flag, node, statement in two_papers:
        assert fillers_of(node)["attribute"] == "PATO:9100001"
        flag.refresh_from_db()
        assert flag.status == GapFlag.STATUS_RESOLVED and flag.resolved_by == curator
        statement.refresh_from_db()
        assert statement.validation["valid"], statement.validation
        assert statement.validation["gaps"] == []
        chosen = node.annotation_set.selected_terms
        assert any(t["id"] == "PATO:9100001" for t in chosen)
    cluster.refresh_from_db()
    assert cluster.status == "mapped" and len(action.changes) == 3
    curation.revert(action, curator)
    for flag, node, statement in two_papers:
        assert fillers_of(node)["attribute"] == flag.placeholder
        flag.refresh_from_db()
        assert flag.status == GapFlag.STATUS_OPEN and flag.resolved_by is None
    cluster.refresh_from_db()
    assert cluster.status == "open"
    with pytest.raises(curation.Refused):
        curation.revert(action, curator)


def test_revert_does_not_overwrite_a_later_change(project, two_papers, people):
    curator, annie = people["owner"], people["annie"]
    cluster = GapCluster.objects.get(project=project)
    action = curation.map_to_term(cluster, curator, "PATO:9100001", "biomass")
    _, node, _ = two_papers[0]
    services.select_term(node.annotation_set, annie, {"id": "PATO:9100002"})
    services.update_node(node, annie, node_data("PATO:9100002"))
    with pytest.raises(curation.Refused):
        curation.revert(action, curator)
    assert fillers_of(node)["attribute"] == "PATO:9100002"
    assert GapFlag.objects.filter(status=GapFlag.STATUS_RESOLVED).count() == 3


def test_map_to_a_prototype_term(project, two_papers, people, ecoskos_release):
    cluster = GapCluster.objects.get(project=project)
    curation.map_to_term(cluster, people["owner"], "ecoskos:0000011")
    _, node, _ = two_papers[0]
    assert fillers_of(node)["attribute"] == "TODO:ecoskos-0000011"
    chosen = [t for t in node.annotation_set.selected_terms if t.get("ecoskos_id")]
    assert chosen and chosen[0]["ecoskos_version"] == "0.5.0"


def test_decompose_previews_then_applies_to_every_statement(
    project, two_papers, people
):
    curator = people["owner"]
    cluster = GapCluster.objects.get(project=project)
    parts = {
        "attribute": {"value": "PATO:9100002", "label": "dry mass"},
        "taxon": {"value": "NCBITaxon:9000003", "label": "Festuca"},
    }
    with pytest.raises(curation.Refused):
        curation.preview_decompose(cluster, TEMPLATE, {"attribute": parts["attribute"]})
    rows = curation.preview_decompose(cluster, TEMPLATE, parts)
    assert len(rows) == 3 and all(r["where"] == "node" for r in rows)
    assert all("dry mass" in r["after"] and r["statements"] for r in rows)
    assert all(fillers_of(n)["attribute"] == f.placeholder for f, n, _ in two_papers)
    action = curation.decompose(cluster, curator, TEMPLATE, parts)
    for flag, node, statement in two_papers:
        assert fillers_of(node) == {
            "attribute": "PATO:9100002",
            "taxon": "NCBITaxon:9000003",
        }
        flag.refresh_from_db()
        assert flag.status == "decomposed"
        statement.refresh_from_db()
        assert statement.validation["valid"], statement.validation
    curation.revert(action, curator)
    assert all(fillers_of(n)["attribute"] == f.placeholder for f, n, _ in two_papers)
    assert all(fillers_of(n)["taxon"] == POA for _, n, _ in two_papers)


def test_decompose_refuses_flags_not_on_a_node(project, aset, people):
    flag = services.flag_gap(
        aset, people["annie"], {"target": QUALITY, "phrase": "vigour"}
    )
    clusters.recluster(project)
    cluster = flag.__class__.objects.get(pk=flag.pk).cluster
    parts = {"attribute": {"value": "PATO:9100002"}, "taxon": {"value": POA}}
    assert curation.preview_decompose(cluster, TEMPLATE, parts)[0]["refused"]
    with pytest.raises(curation.Refused):
        curation.decompose(cluster, people["owner"], TEMPLATE, parts)


def test_keep_as_text_needs_a_note_and_leaves_exports(project, two_papers, people):
    curator = people["owner"]
    cluster = GapCluster.objects.get(project=project)
    with pytest.raises(curation.Refused):
        curation.keep_as_text(cluster, curator, "  ")
    action = curation.keep_as_text(cluster, curator, "Site jargon; no term needed.")
    (flag, node, statement), _, _ = two_papers
    flag.refresh_from_db()
    assert flag.status == "kept_as_text"
    assert fillers_of(node)["attribute"] == flag.placeholder  # still unresolved
    kept = checking.kept_as_text(node.annotation_set)
    assert set(kept) == {flag.placeholder, two_papers[1][0].placeholder}
    records = {
        "node_definitions": [
            {
                "node": "node:h1",
                "fillers": [{"var": "attribute", "value": flag.placeholder}],
            }
        ],
        "nodes": [{"id": "node:h1", "entity_term": flag.placeholder}],
    }
    out = gap_text.keep_as_text(records, kept)
    assert out["node_definitions"] == []
    assert out["nodes"][0]["entity_term"] == "grass biomass"
    assert records["nodes"][0]["entity_term"] == flag.placeholder  # a copy
    curation.revert(action, curator)
    flag.refresh_from_db()
    assert (
        flag.status == GapFlag.STATUS_OPEN
        and checking.kept_as_text(node.annotation_set) == {}
    )


def test_request_term_and_undo(project, two_papers, people):
    curator = people["owner"]
    cluster = GapCluster.objects.get(project=project)
    good = {
        "label": "grass biomass",
        "definition": "A biomass that grasses make.",
        "nearest_upstream": "PATO:0000125",
    }
    with pytest.raises(curation.Refused):
        curation.request_term(cluster, curator, **{**good, "definition": "Grass mass"})
    with pytest.raises(curation.Refused):
        curation.request_term(
            cluster, curator, **{**good, "nearest_upstream": "ecoskos:0000011"}
        )
    made = curation.request_term(cluster, curator, **good)
    assert made.target_ontology == curation.default_target(cluster)
    assert made.synonyms == ["Grass-biomasses", "grass  biomass."]
    assert set(cluster.flags.values_list("status", flat=True)) == {"requested"}
    assert not hasattr(made, "iri")  # Loom never mints
    action = ClusterAction.objects.get(action="request")
    curation.revert(action, curator)
    assert not TermRequest.objects.exists()
    assert set(cluster.flags.values_list("status", flat=True)) == {"open"}


# ── term requests leave as issues ────────────────────────────────────────────


@pytest.fixture
def term_request(project, two_papers, people):
    cluster = GapCluster.objects.get(project=project)
    return curation.request_term(
        cluster,
        people["owner"],
        label="grass's biomass",
        definition="A biomass that grasses make.",
        nearest_upstream="PATO:0000125",
        target_ontology="PATO",
    )


class Response:
    def __init__(self, body):
        self.body = body

    def read(self):
        return json.dumps(self.body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_send_opens_one_issue_per_request(term_request, people, settings, monkeypatch):
    settings.ECOSKOS_REPO, settings.ECOSKOS_GITHUB_TOKEN = "eco/ecoskos", "secret-token"
    people["owner"].orcid = "0000-0002-1825-0097"
    people["owner"].save()
    sent = []

    def urlopen(request, timeout):
        sent.append(request)
        return Response({"html_url": "https://github.com/eco/ecoskos/issues/7"})

    monkeypatch.setattr(requests.urllib.request, "urlopen", urlopen)
    results = requests.send(
        requests.pending(term_request.cluster.project), people["owner"]
    )
    assert [r["url"] for r in results] == ["https://github.com/eco/ecoskos/issues/7"]
    (call,) = sent
    assert call.full_url == "https://api.github.com/repos/eco/ecoskos/issues"
    assert call.get_method() == "POST"
    assert call.headers["Authorization"] == "Bearer secret-token"
    body = json.loads(call.data)
    assert set(body) == {"title", "body", "labels"}
    # As the ecoskos repository's new-term issue form has them.
    assert body["title"] == "[term] grass's biomass" and body["labels"] == ["new term"]
    for heading in (
        "Preferred label",
        "Definition",
        "Synonyms",
        "Closest existing terms",
        "Where should this eventually live?",
        "Where did you need it?",
        "Your ORCID",
    ):
        assert f"### {heading}\n\n" in body["body"]
    assert "### Your ORCID\n\nhttps://orcid.org/0000-0002-1825-0097" in body["body"]
    assert "2 source documents" in body["body"]
    term_request.refresh_from_db()
    assert term_request.issue_url.endswith("/issues/7") and term_request.payload == body
    event = AuditEvent.objects.get(action="ecoskos.request.send")
    assert "secret-token" not in json.dumps(event.diff)
    assert requests.pending(term_request.cluster.project) == []


def test_a_failed_send_is_reported_and_kept(
    term_request, people, settings, monkeypatch
):
    settings.ECOSKOS_REPO, settings.ECOSKOS_GITHUB_TOKEN = "eco/ecoskos", "secret-token"

    def urlopen(request, timeout):
        raise requests.urllib.error.HTTPError(request.full_url, 401, "no", {}, None)

    monkeypatch.setattr(requests.urllib.request, "urlopen", urlopen)
    (result,) = requests.send([term_request], people["owner"])
    assert result["error"] == "GitHub refused the issue (401)"
    term_request.refresh_from_db()
    assert term_request.issue_url == ""


def test_without_a_token_the_batch_is_exported(term_request, people, settings):
    settings.ECOSKOS_GITHUB_TOKEN = ""
    assert not requests.can_send()
    with pytest.raises(requests.SendError):
        requests.send([term_request], people["owner"])
    batch = requests.export([term_request], people["owner"])
    assert "## [term] grass's biomass" in batch["markdown"]
    assert "### Definition\n\nA biomass that grasses make." in batch["markdown"]
    shell = batch["shell"]
    n = term_request.pk
    assert f'ISSUE_{n}=""' in shell and f'[ -n "$ISSUE_{n}" ]' in shell
    assert "python scripts/ecoskos.py new" in shell
    assert f"--label {shlex.quote(term_request.label)}" in shell
    assert "--alt 'Grass-biomasses'" in shell or "--alt Grass-biomasses" in shell
    assert "--target PATO" in shell and "--broad-match PATO:0000125" in shell
    # No ORCID on record: the script asks for the creator the ecoskos CLI needs.
    assert '--creator "${ECOSKOS_ORCID:?set ECOSKOS_ORCID (--creator)}"' in shell
    assert f'--issue "$ISSUE_{n}"' in shell
    assert AuditEvent.objects.get(action="ecoskos.request.export").diff["sha256"]
    settings.ECOSKOS_REPO = "eco/ecoskos"
    with pytest.raises(ValueError):
        requests.record_issue(term_request, "https://example.org/x", people["owner"])
    requests.record_issue(
        term_request, "https://github.com/eco/ecoskos/issues/9", people["owner"]
    )
    assert requests.pending(term_request.cluster.project) == []


# ── the pages ────────────────────────────────────────────────────────────────


def test_curator_pages(client, project, two_papers, people):
    client.force_login(people["annie"])
    queue = reverse("ecoskos-queue", args=[project.pk])
    assert client.get(queue).status_code == 403
    client.force_login(people["rita"])  # a reviewer
    page = client.get(queue)
    assert page.status_code == 200 and "Grass-biomasses" in page.content.decode()
    cluster = GapCluster.objects.get(project=project)
    detail = client.get(reverse("ecoskos-cluster", args=[cluster.pk])).content.decode()
    assert "<mark>grass biomass</mark>" in detail
    action = reverse("ecoskos-action", args=[cluster.pk, "decompose"])
    parts = "attribute = PATO:9100002 | dry mass\ntaxon = NCBITaxon:9000003"
    preview = client.post(action, {"template": TEMPLATE, "parts": parts})
    assert "Apply to every flagged node" in preview.content.decode()
    assert GapFlag.objects.filter(status="decomposed").count() == 0
    client.post(action, {"template": TEMPLATE, "parts": parts, "confirm": "1"})
    assert GapFlag.objects.filter(status="decomposed").count() == 3
    undo = ClusterAction.objects.get(action="decompose")
    client.post(reverse("ecoskos-revert", args=[undo.pk]))
    assert GapFlag.objects.filter(status="open").count() == 3
    terms = client.get(
        reverse("ecoskos-cluster-terms", args=[cluster.pk]), {"q": "biomass"}
    )
    assert terms.status_code == 200 and "candidates" in terms.json()
    client.post(
        reverse("ecoskos-action", args=[cluster.pk, "map"]), {"id": "PATO:9100001"}
    )
    assert GapFlag.objects.filter(status="resolved").count() == 3
    requests_page = client.get(reverse("ecoskos-requests", args=[project.pk]))
    assert requests_page.status_code == 200
    assert (
        client.get(reverse("ecoskos-export", args=[project.pk, "sh"])).status_code
        == 200
    )
    assert (
        client.get(reverse("ecoskos-export", args=[project.pk, "exe"])).status_code
        == 404
    )
    assert Statement.objects.count() == 3
