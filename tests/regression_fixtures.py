"""Regression fixture reproducing the 2026-10-30 gold-set export failures.

The four gold-set exports were invalid against every CAMO schema, including
the 0.7.4 they were annotated under. This builds a small graph that hits each
cause, through the same HTTP write path an annotator uses (node/edge create
views → service layer), so the fixture stays faithful as that path changes:

- two nodes whose entity_term is the same ``WD:`` QID (the old id generator
  returned the entity_term as the node id, so they collided)
- an annotator whose ORCID is stored without the ``orcid:`` prefix
- a span grounding both an edge and a node
- an edge carrying the 0.7.4 ``claim_strength`` slot
- ``taxonomic_scope`` on a node (removed in CAMO 0.7.7)
"""

from __future__ import annotations

from django.test import Client

REGRESSION_TEXT = (
    "Grazing by Bison bison reduced Bison bison forage biomass in mixed-grass "
    "prairie plots."
)
REGRESSION_ORCID = "0000-0002-1825-0097"
SHARED_QID = "WD:Q184202"  # Bison bison — shared by both nodes


def build_regression_graph(schema_version, *, username="gold_annotator"):
    """Create project → document → assignment → graph and annotate it through
    the annotation views. Returns the CausalGraph."""
    from django.contrib.auth import get_user_model

    from apps.annotation.models import CausalGraph
    from apps.annotation.services import create_graph
    from apps.documents.services import create_span
    from apps.projects.models import Assignment, Document, Project, ProjectMembership

    User = get_user_model()
    user = User.objects.create_user(username, password="pw", orcid=REGRESSION_ORCID)
    project = Project.objects.create(
        name="Gold regression", created_by=user, active_schema=schema_version
    )
    ProjectMembership.objects.create(project=project, user=user, role="annotator")
    document = Document.objects.create(
        project=project,
        source="manual",
        title="Bison grazing and prairie forage",
        authors=["Stover, A.", "Ng, B."],
        year=2017,
        doi="10.5555/stover.2017",
        journal="Prairie Ecology",
        canonical_text=REGRESSION_TEXT,
    )
    Assignment.objects.create(
        project=project,
        document=document,
        annotator=user,
        assigned_by=user,
        status=Assignment.STATUS_ASSIGNED,
    )
    graph = create_graph(document, user, schema_version)

    start = REGRESSION_TEXT.index("Grazing")
    end = REGRESSION_TEXT.index(" in mixed")
    span = create_span(document, start, end, created_by=user)

    client = Client()
    client.force_login(user)
    base = f"/annotation/{project.pk}/documents/{document.pk}/annotate"

    for payload in (
        {
            "name": "Bison grazing",
            "entity_type": "taxon",
            "entity_term": SHARED_QID,
            "_source_span_pks": [str(span.pk)],
        },
        {
            "name": "Forage biomass",
            "entity_type": "environmental_variable",
            "entity_term": SHARED_QID,
            "measured_attribute": "biomass",
            "state_or_change_qualifier": "decreased",
            "taxonomic_scope": [SHARED_QID, "native grasses"],
        },
    ):
        resp = client.post(f"{base}/nodes/", payload, HTTP_HX_REQUEST="true")
        assert resp.status_code == 200, resp.content.decode()[:2000]

    graph = CausalGraph.objects.get(pk=graph.pk)
    subject = graph.nodes.get(name="Bison grazing")
    obj = graph.nodes.get(name="Forage biomass")
    resp = client.post(
        f"{base}/edges/",
        {
            "subject": subject.node_id,
            "object": obj.node_id,
            "predicate": "causes",
            # The pre-0.8.0 slot name. Under 0.7.4 it *is* the slot; under
            # 0.8.0 it is an alias of causal_language.
            "claim_strength": "direct_causal",
            "philosophical_accounts": ["counterfactual"],
            "original_sentence": REGRESSION_TEXT,
            "_source_span_pks": [str(span.pk)],
        },
        HTTP_HX_REQUEST="true",
    )
    assert resp.status_code == 200, resp.content.decode()[:2000]
    return graph
