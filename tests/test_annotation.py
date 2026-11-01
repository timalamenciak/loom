"""
Phase 5 tests: WorkSession model, session timer service, annotation views.

Pure-Python tests (no DB) cover service helpers.
DB tests cover session open/close, heartbeat accumulation, node/edge create,
submit flow, and assignment status transitions.
"""

import json

import pytest

# ---------------------------------------------------------------------------
# Pure-Python tests (no DB)
# ---------------------------------------------------------------------------


class TestUnflattenPost:
    def test_flat(self):
        from apps.annotation.services import _unflatten_post

        data = {"predicate": "positive", "claim_strength": "causal"}
        assert _unflatten_post(data) == data

    def test_nested(self):
        from apps.annotation.services import _unflatten_post

        data = {"mediation__has_mediator": "true", "predicate": "positive"}
        result = _unflatten_post(data)
        assert result["predicate"] == "positive"
        assert result["mediation"] == {"has_mediator": "true"}

    def test_empty(self):
        from apps.annotation.services import _unflatten_post

        assert _unflatten_post({}) == {}


class TestDictGetFilter:
    def test_simple_key(self):
        from apps.annotation.templatetags.annotation_extras import dict_get

        d = {"predicate": "positive"}
        assert dict_get(d, "predicate") == "positive"

    def test_missing_key(self):
        from apps.annotation.templatetags.annotation_extras import dict_get

        assert dict_get({"a": 1}, "b") == ""

    def test_nested_key(self):
        from apps.annotation.templatetags.annotation_extras import dict_get

        d = {"mediation": {"has_mediator": "true"}}
        assert dict_get(d, "mediation__has_mediator") == "true"

    def test_non_dict_returns_empty(self):
        from apps.annotation.templatetags.annotation_extras import dict_get

        assert dict_get("not a dict", "key") == ""
        assert dict_get(None, "key") == ""

    def test_nested_missing(self):
        from apps.annotation.templatetags.annotation_extras import dict_get

        d = {"mediation": {"has_mediator": "true"}}
        assert dict_get(d, "mediation__other") == ""


class TestSchemaFieldRendering:
    def test_nested_edit_value_is_repopulated(self):
        from django.template.loader import render_to_string

        html = render_to_string(
            "annotation/partials/form_field.html",
            {
                "slot": {
                    "name": "mediator_notes",
                    "label": "Mediator Notes",
                    "widget": "text",
                    "required": False,
                    "description": "",
                },
                "prefix": "mediation__",
                "current_data": {"mediation": {"mediator_notes": "soil moisture"}},
            },
        )
        assert 'name="mediation__mediator_notes"' in html
        assert 'value="soil moisture"' in html

    def test_false_string_does_not_check_boolean(self):
        from django.template.loader import render_to_string

        html = render_to_string(
            "annotation/partials/form_field.html",
            {
                "slot": {
                    "name": "dose_response",
                    "label": "Dose Response",
                    "widget": "checkbox",
                },
                "prefix": "strength__",
                "current_data": {"strength": {"dose_response": "false"}},
            },
        )
        assert "checked" not in html

    def test_multivalued_ontology_field_renders_autocomplete(self):
        from django.template.loader import render_to_string

        html = render_to_string(
            "annotation/partials/form_field.html",
            {
                "slot": {
                    "name": "conditioned_by",
                    "label": "Conditioned By",
                    "widget": "ontology_autocomplete",
                    "required": False,
                    "description": "",
                    "multivalued": True,
                    "ontology_prefixes": ["ENVO", "PATO"],
                },
                "prefix": "",
                "current_data": {"conditioned_by": ["ENVO:1", "PATO:2"]},
            },
        )

        assert 'data-ontology-prefixes="ENVO,PATO"' in html
        assert 'data-ontology-multivalue="true"' in html
        assert 'name="conditioned_by"' in html
        assert "ENVO:1" in html
        assert "PATO:2" in html
        assert "<textarea" not in html


# ---------------------------------------------------------------------------
# DB fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def project_and_user(db):
    from django.contrib.auth import get_user_model

    from apps.projects.models import Project, ProjectMembership

    User = get_user_model()
    user = User.objects.create_user("annotator1", password="pw")
    project = Project.objects.create(name="Test Project", created_by=user)
    ProjectMembership.objects.create(project=project, user=user, role="annotator")
    return project, user


@pytest.fixture
def schema_version(frozen_schema_040):
    """Load the CAMO schema so tests can create graphs.

    Pinned to 0.4.0 — see conftest.frozen_schema_040 for why (payloads below
    use 0.4.x-era enum vocabulary not yet migrated to the current schema).
    """
    return frozen_schema_040


@pytest.fixture
def schema_version_042(frozen_schema_042):
    """Load CAMO 0.4.2 for SourceDocument enum-autocomplete coverage.

    Pinned deliberately — see conftest.frozen_schema_042.
    """
    return frozen_schema_042


@pytest.fixture
def document(project_and_user):
    project, user = project_and_user
    from apps.projects.models import Document

    return Document.objects.create(
        project=project,
        source="manual",
        title="Buckthorn invasion drives nitrogen cycling",
        canonical_text="Rhamnus cathartica increases soil nitrogen availability.",
    )


@pytest.fixture
def assignment(project_and_user, document):
    project, user = project_and_user
    from apps.projects.models import Assignment

    return Assignment.objects.create(
        project=project,
        document=document,
        annotator=user,
        assigned_by=user,
        status=Assignment.STATUS_ASSIGNED,
    )


@pytest.fixture
def graph(project_and_user, document, schema_version):
    project, user = project_and_user
    from apps.annotation.models import CausalGraph

    return CausalGraph.objects.create(
        document=document,
        annotator=user,
        schema_version=schema_version,
    )


# ---------------------------------------------------------------------------
# WorkSession model tests
# ---------------------------------------------------------------------------


class TestWorkSessionModel:
    def test_create_session(self, assignment, project_and_user):
        from apps.annotation.models import WorkSession

        _, user = project_and_user
        session = WorkSession.objects.create(assignment=assignment, annotator=user)
        assert session.active_seconds == 0
        assert session.ended_at is None
        assert str(user.username) in str(session)

    def test_open_session_creates(self, assignment, project_and_user):
        from apps.annotation.services import open_session

        _, user = project_and_user
        session = open_session(assignment, user)
        assert session.pk is not None
        assert session.ended_at is None

    def test_open_session_reuses(self, assignment, project_and_user):
        from apps.annotation.services import open_session

        _, user = project_and_user
        s1 = open_session(assignment, user)
        s2 = open_session(assignment, user)
        assert s1.pk == s2.pk

    def test_open_session_rejects_wrong_annotator(self, assignment, project_and_user):
        from django.contrib.auth import get_user_model

        from apps.annotation.services import open_session

        other = get_user_model().objects.create_user("other-annotator")
        with pytest.raises(ValueError, match="own the assignment"):
            open_session(assignment, other)

    def test_heartbeat_accumulates(self, assignment, project_and_user):
        from apps.annotation.services import heartbeat, open_session

        _, user = project_and_user
        session = open_session(assignment, user)
        heartbeat(session, active_delta=15, idle_delta=0)
        heartbeat(session, active_delta=10, idle_delta=5)
        assert session.active_seconds == 25
        assert session.idle_seconds == 5

    def test_close_session(self, assignment, project_and_user):
        from apps.annotation.services import close_session, open_session

        _, user = project_and_user
        session = open_session(assignment, user)
        close_session(session)
        assert session.ended_at is not None
        assert session.open_seconds >= 0

    def test_close_session_sets_open_seconds(self, assignment, project_and_user):
        from apps.annotation.services import close_session, heartbeat, open_session

        _, user = project_and_user
        session = open_session(assignment, user)
        heartbeat(session, 30, 0)
        close_session(session)
        assert session.active_seconds == 30
        assert session.open_seconds >= 0


# ---------------------------------------------------------------------------
# Annotation view tests
# ---------------------------------------------------------------------------


class TestAnnotationView:
    def test_requires_login(self, document, client):
        url = f"/annotation/1/documents/{document.pk}/annotate/"
        resp = client.get(url)
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_non_member_forbidden(self, project_and_user, document, schema_version, db):
        from django.contrib.auth import get_user_model
        from django.test import Client

        get_user_model().objects.create_user("outsider", password="pw")
        client = Client()
        client.login(username="outsider", password="pw")
        project, _ = project_and_user
        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
        resp = client.get(url)
        assert resp.status_code == 403

    def test_unassigned_member_cannot_open_workspace(
        self, project_and_user, document, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        client = Client()
        client.force_login(user)

        resp = client.get(f"/annotation/{project.pk}/documents/{document.pk}/annotate/")

        assert resp.status_code == 403
        assert not CausalGraph.objects.filter(
            document=document, annotator=user
        ).exists()

    def test_get_creates_graph_and_advances_assignment(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import CausalGraph
        from apps.projects.models import Assignment

        project, user = project_and_user
        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
        resp = client.get(url)
        assert resp.status_code == 200

        # Graph created
        assert CausalGraph.objects.filter(document=document, annotator=user).exists()

        # Assignment advanced
        assignment.refresh_from_db()
        assert assignment.status == Assignment.STATUS_IN_PROGRESS

    def test_get_opens_session(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import WorkSession

        project, user = project_and_user
        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
        client.get(url)
        assert WorkSession.objects.filter(assignment=assignment).exists()

    def test_pdf_backed_workspace_keeps_selectable_canonical_text(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        project, user = project_and_user
        document.pdf_file.name = "pdfs/example.pdf"
        document.save(update_fields=["pdf_file"])
        client = Client()
        client.force_login(user)

        response = client.get(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
        )

        assert response.status_code == 200
        assert b"Text from PDF" in response.content
        assert b'id="canonical-text"' in response.content
        assert b"span-select.js" in response.content
        assert b'id="excerpt-bin"' in response.content

    def test_workspace_has_graph_preview_affordance(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        project, user = project_and_user
        client = Client()
        client.force_login(user)

        response = client.get(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
        )

        assert response.status_code == 200
        assert b'data-document-view-button="graph"' in response.content
        assert b"/annotate/preview/" in response.content
        assert b"js/graph-preview.js" in response.content
        assert b"vendor/vis-network" in response.content

    def test_returned_assignment_resumes_in_progress(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        from apps.projects.models import Assignment

        project, user = project_and_user
        assignment.status = Assignment.STATUS_RETURNED
        assignment.save(update_fields=["status"])
        client = Client()
        client.force_login(user)

        response = client.get(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
        )

        assignment.refresh_from_db()
        assert response.status_code == 200
        assert assignment.status == Assignment.STATUS_IN_PROGRESS

    def test_get_handles_duplicate_existing_graphs(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        graph1 = CausalGraph.objects.create(
            document=document,
            annotator=user,
            schema_version=schema_version,
        )
        graph2 = CausalGraph.objects.create(
            document=document,
            annotator=user,
            schema_version=schema_version,
        )
        client = Client()
        client.login(username=user.username, password="pw")

        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
        resp = client.get(url)

        assert resp.status_code == 200
        assert (
            CausalGraph.objects.filter(document=document, annotator=user).count() == 2
        )
        assignment.refresh_from_db()
        assert assignment.graph_id in {graph1.pk, graph2.pk}


# ---------------------------------------------------------------------------
# Node / Edge CRUD tests
# ---------------------------------------------------------------------------


class TestNodeCreate:
    def test_create_node_htmx(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Node

        project, user = project_and_user
        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/nodes/"
        resp = client.post(
            url,
            {
                "entity_type": "biotic",
                "entity_term": "WD:Q712036",
                "direction": "increases",
            },
            HTTP_HX_REQUEST="true",
        )
        assert resp.status_code == 200
        assert Node.objects.filter(graph=graph).exists()
        node = Node.objects.filter(graph=graph).first()
        assert node.data.get("entity_type") == "biotic"

    def test_wikidata_hint_fields_do_not_block_node_save(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        """The `<slot>_term_label` / `<slot>_term_def` hidden inputs that
        form_field.html renders next to any wikidata_live ontology_autocomplete
        field (see static/js/ontology-autocomplete.js's _selectTerm) are
        Loom-managed metadata, not schema slots. Posting them straight through
        to bind_form_data made it reject them ("not defined by the active
        schema") and blocked every save of a node using a wikidata_live field
        (e.g. entity_term's default ontology_routing route) — exactly what a
        real browser submission always includes once a Wikidata term is
        picked."""
        from django.test import Client

        from apps.annotation.models import Node

        project, user = project_and_user
        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/nodes/"
        resp = client.post(
            url,
            {
                "entity_type": "biotic",
                "entity_term": "WD:Q712036",
                "entity_term_term_label": "Some Taxon",
                "entity_term_term_def": "a species of something",
                "direction": "increases",
            },
            HTTP_HX_REQUEST="true",
        )
        assert resp.status_code == 200, resp.content.decode()
        assert Node.objects.filter(graph=graph).exists()

    def test_unknown_schema_slot_is_rejected(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Node

        project, user = project_and_user
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/nodes/",
            {"entity_type": "biotic", "invented_slot": "not allowed"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 422
        assert response["HX-Retarget"] == "#form-panel"
        assert b"not defined by the active schema" in response.content
        assert not Node.objects.filter(graph=graph).exists()

    def test_multivalued_schema_slot_is_stored_as_list(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Node

        project, user = project_and_user
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/nodes/",
            {"entity_type": "biotic", "part_qualifiers": "PATO:1\nPATO:2"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 200
        assert Node.objects.get(graph=graph).data["part_qualifiers"] == [
            "PATO:1",
            "PATO:2",
        ]

    def test_multiple_excerpts_can_ground_a_node(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Node
        from apps.documents.services import create_span

        project, user = project_and_user
        first = create_span(document, 0, 18, created_by=user)
        second = create_span(document, 19, 28, created_by=user)
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/nodes/",
            {
                "entity_type": "biotic",
                "source_spans": [str(first.pk), str(second.pk)],
            },
            HTTP_HX_REQUEST="true",
        )

        node = Node.objects.get(graph=graph)
        assert response.status_code == 200
        assert set(node.spans.values_list("pk", flat=True)) == {first.pk, second.pk}
        assert b'hx-swap-oob="true"' in response.content

    def test_excerpt_can_ground_multiple_nodes(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Node
        from apps.documents.services import create_span

        project, user = project_and_user
        existing = Node.objects.create(
            graph=graph, name="Existing", data={}, schema_version=schema_version
        )
        span = create_span(document, 0, 18, created_by=user)
        span.nodes.set([existing])
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/nodes/",
            {"entity_type": "biotic", "source_spans": [str(span.pk)]},
            HTTP_HX_REQUEST="true",
        )

        span.refresh_from_db()
        assert response.status_code == 200
        new_node = Node.objects.exclude(pk=existing.pk).get(graph=graph)
        assert set(span.nodes.values_list("pk", flat=True)) == {
            existing.pk,
            new_node.pk,
        }

    def test_delete_node_also_deletes_connected_edges(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Edge, Node
        from apps.audit.models import AuditEvent

        project, user = project_and_user
        subject = Node.objects.create(
            graph=graph, name="Subject", data={}, schema_version=schema_version
        )
        object_node = Node.objects.create(
            graph=graph, name="Object", data={}, schema_version=schema_version
        )
        edge = Edge.objects.create(
            graph=graph,
            subject=subject,
            object=object_node,
            data={},
            schema_version=schema_version,
        )
        client = Client()
        client.force_login(user)

        resp = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
            f"nodes/{subject.pk}/delete/",
            HTTP_HX_REQUEST="true",
        )

        assert resp.status_code == 200
        assert not Node.objects.filter(pk=subject.pk).exists()
        assert not Edge.objects.filter(pk=edge.pk).exists()
        assert AuditEvent.objects.filter(action="edge.delete").exists()
        assert AuditEvent.objects.filter(action="node.delete").exists()


class TestSourceDocumentForm:
    def test_study_ecosystem_renders_enum_autocomplete(
        self, project_and_user, document, assignment, schema_version_042
    ):
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        graph = CausalGraph.objects.create(
            document=document,
            annotator=user,
            schema_version=schema_version_042,
        )
        assignment.graph = graph
        assignment.save(update_fields=["graph"])
        client = Client()
        client.force_login(user)

        response = client.get(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/source-document/",
            HTTP_HX_REQUEST="true",
        )

        html = response.content.decode()
        assert response.status_code == 200
        assert 'id="id_study_ecosystem_display"' in html
        assert "data-enum-autocomplete" in html
        assert 'data-hidden-target="id_study_ecosystem"' in html
        assert 'name="study_ecosystem"' in html
        assert "temperate_subhumid_grasslands" in html
        assert "T4.5 Temperate subhumid grasslands" in html

    def test_study_ecosystem_saves_enum_value_from_autocomplete(
        self, project_and_user, document, assignment, schema_version_042
    ):
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        graph = CausalGraph.objects.create(
            document=document,
            annotator=user,
            schema_version=schema_version_042,
        )
        assignment.graph = graph
        assignment.save(update_fields=["graph"])
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/source-document/save/",
            {"study_ecosystem": "temperate_subhumid_grasslands"},
            HTTP_HX_REQUEST="true",
        )

        graph.refresh_from_db()
        assert response.status_code == 200
        assert graph.source_document["study_ecosystem"] == (
            "temperate_subhumid_grasslands"
        )

    def test_study_ecosystem_rejects_display_label_without_hidden_enum_value(
        self, project_and_user, document, assignment, schema_version_042
    ):
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        graph = CausalGraph.objects.create(
            document=document,
            annotator=user,
            schema_version=schema_version_042,
        )
        assignment.graph = graph
        assignment.save(update_fields=["graph"])
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/source-document/save/",
            {"study_ecosystem": "T4.5 Temperate subhumid grasslands"},
            HTTP_HX_REQUEST="true",
        )

        graph.refresh_from_db()
        assert response.status_code == 422
        assert "study_ecosystem" not in graph.source_document
        assert b"Select a value defined by the active schema." in response.content


class TestStudyCoordinatesWidget:
    """study_coordinates is multivalued and class-ranged (range: StudyCoordinates,
    inlined_as_list: true). It previously used the generic "textarea" widget,
    which posts a flat string under the bare field name; the binder rejects
    that for any class-ranged slot ("Use the schema-defined nested fields for
    this value."). It now uses the dedicated "coordinate_list" widget, which
    posts study_coordinates__<index>__latitude / __longitude instead.
    """

    def test_renders_coordinate_list_widget_not_flat_textarea(
        self, project_and_user, document, assignment, latest_schema
    ):
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        graph = CausalGraph.objects.create(
            document=document, annotator=user, schema_version=latest_schema
        )
        assignment.graph = graph
        assignment.save(update_fields=["graph"])
        client = Client()
        client.force_login(user)

        response = client.get(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/source-document/",
            HTTP_HX_REQUEST="true",
        )

        html = response.content.decode()
        assert response.status_code == 200
        assert "data-coordinate-list" in html
        assert 'data-field-name="study_coordinates"' in html
        assert 'id="id_study_coordinates_entry"' in html
        assert 'data-coordinate-item-field="coordinate_location_basis"' in html
        assert "Exact site" in html
        assert "Save location" in html
        assert '<textarea name="study_coordinates"' not in html

    def test_country_and_state_render_once_inline_in_widget_order(
        self, project_and_user, document, assignment, latest_schema
    ):
        """study_country / study_state_or_province must be embedded inside the
        coordinate_list widget (coordinates > country > state > Save location),
        not also rendered a second time at their normal top-level schema
        position — otherwise the annotator sees (and could fill in) the field
        twice."""
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        graph = CausalGraph.objects.create(
            document=document, annotator=user, schema_version=latest_schema
        )
        assignment.graph = graph
        assignment.save(update_fields=["graph"])
        client = Client()
        client.force_login(user)

        response = client.get(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/source-document/",
            HTTP_HX_REQUEST="true",
        )
        html = response.content.decode()

        assert response.status_code == 200
        # `name="..."` (not `id="..."`) is unambiguous here: the widget's own
        # data-country-field-id="id_study_country" attribute also contains the
        # substring `id="id_study_country"`, which would make an `id=` count a
        # false positive.
        assert html.count('name="study_country"') == 1
        assert html.count('name="study_state_or_province"') == 1

        widget_start = html.index("data-coordinate-list")
        widget_end = html.index("data-coordinate-listbox")
        entry_pos = html.index("id_study_coordinates_entry", widget_start)
        country_pos = html.index('name="study_country"', widget_start)
        state_pos = html.index('name="study_state_or_province"', widget_start)
        basis_pos = html.index(
            'data-coordinate-item-field="coordinate_location_basis"',
            widget_start,
        )
        save_pos = html.index("data-coordinate-save", widget_start)
        assert entry_pos < country_pos < state_pos < basis_pos < save_pos < widget_end

    def test_saves_nested_coordinates_without_binder_error(
        self, project_and_user, document, assignment, latest_schema
    ):
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        graph = CausalGraph.objects.create(
            document=document, annotator=user, schema_version=latest_schema
        )
        assignment.graph = graph
        assignment.save(update_fields=["graph"])
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/source-document/save/",
            {
                "study_coordinates__0__latitude": "43.466752",
                "study_coordinates__0__longitude": "-80.5371904",
                "study_coordinates__0__coordinate_location_basis": "exact_site",
                "study_country": "Canada",
                "study_state_or_province": "Ontario",
            },
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 200, response.content.decode()
        graph.refresh_from_db()
        # Later schemas may add defaulted StudyCoordinates slots (0.7.8 added
        # geodetic_datum, ifabsent WGS84); the posted values must round-trip.
        (saved,) = graph.source_document["study_coordinates"]
        assert {
            k: saved[k] for k in ("latitude", "longitude", "coordinate_location_basis")
        } == {
            "latitude": 43.466752,
            "longitude": -80.5371904,
            "coordinate_location_basis": ["exact_site"],
        }
        assert graph.source_document["study_country"] == "Canada"

    def test_flat_string_posted_to_bare_slot_is_rejected(
        self, project_and_user, document, assignment, latest_schema
    ):
        """A flat post under the bare slot name (the old broken shape) must
        still be rejected — this is the schema binder's job, not the widget's.
        Guards against ever "fixing" this by loosening the binder instead of
        rendering the correct nested fields."""
        from django.test import Client

        from apps.annotation.models import CausalGraph

        project, user = project_and_user
        graph = CausalGraph.objects.create(
            document=document, annotator=user, schema_version=latest_schema
        )
        assignment.graph = graph
        assignment.save(update_fields=["graph"])
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/source-document/save/",
            {"study_coordinates": "43.466752,-80.5371904"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 422
        assert (
            b"Use the schema-defined nested fields for this value." in response.content
        )


class TestEdgeCreate:
    def test_create_edge_htmx(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Edge, Node

        project, user = project_and_user
        client = Client()
        client.login(username=user.username, password="pw")

        # Create two nodes first
        node_a = Node.objects.create(
            graph=graph,
            name="Soil N",
            data={"entity_type": "abiotic"},
            schema_version=schema_version,
        )
        node_b = Node.objects.create(
            graph=graph,
            name="Plant biomass",
            data={"entity_type": "biotic"},
            schema_version=schema_version,
        )

        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/edges/"
        resp = client.post(
            url,
            {
                "subject": node_a.node_id,
                "object": node_b.node_id,
                "predicate": "positively_regulates",
                "claim_strength": "tendency",
                "certainty_grade": "0.8",
            },
            HTTP_HX_REQUEST="true",
        )
        assert resp.status_code == 200
        assert Edge.objects.filter(graph=graph).exists()
        edge = Edge.objects.filter(graph=graph).first()
        assert edge.subject == node_a
        assert edge.predicate == "positively_regulates"
        assert edge.data["certainty_grade"] == 0.8

    def test_edge_missing_nodes_returns_400(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        project, user = project_and_user
        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/edges/"
        resp = client.post(
            url, {"predicate": "positively_regulates"}, HTTP_HX_REQUEST="true"
        )
        assert resp.status_code == 400

    def test_multiple_excerpts_can_ground_an_edge(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Edge, Node
        from apps.documents.services import create_span

        project, user = project_and_user
        first = create_span(document, 0, 18, created_by=user)
        second = create_span(document, 19, 28, created_by=user)
        subject = Node.objects.create(
            graph=graph, name="Buckthorn", data={}, schema_version=schema_version
        )
        object_node = Node.objects.create(
            graph=graph, name="Nitrogen", data={}, schema_version=schema_version
        )
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/edges/",
            {
                "subject": subject.node_id,
                "object": object_node.node_id,
                "predicate": "positively_regulates",
                "source_spans": [str(first.pk), str(second.pk)],
            },
            HTTP_HX_REQUEST="true",
        )

        edge = Edge.objects.get(graph=graph)
        assert response.status_code == 200
        assert set(edge.spans.values_list("pk", flat=True)) == {first.pk, second.pk}

    def test_selected_excerpts_prefill_and_pin_edge_form(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.documents.services import create_span

        project, user = project_and_user
        first = create_span(document, 0, 18, created_by=user)
        second = create_span(document, 19, 28, created_by=user)
        client = Client()
        client.force_login(user)

        response = client.get(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/edges/new/"
            f"?span_pks={first.pk},{second.pk}",
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 200
        assert response.content.count(b'name="source_spans"') == 2
        assert response.content.count(b"checked") >= 2
        assert b"Source Spans" in response.content
        assert b"[...]" in response.content

    def test_service_rejects_nodes_from_another_graph(
        self, project_and_user, document, graph, schema_version
    ):
        from apps.annotation.models import CausalGraph, Node
        from apps.annotation.services import create_edge

        project, user = project_and_user
        other_graph = CausalGraph.objects.create(
            document=document, annotator=user, schema_version=schema_version
        )
        local = Node.objects.create(
            graph=graph, name="Local", data={}, schema_version=schema_version
        )
        foreign = Node.objects.create(
            graph=other_graph, name="Foreign", data={}, schema_version=schema_version
        )

        with pytest.raises(ValueError, match="endpoints"):
            create_edge(graph, local, foreign, {})


# ---------------------------------------------------------------------------
# Heartbeat tests
# ---------------------------------------------------------------------------


class TestHeartbeat:
    def test_heartbeat_accumulates(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        from apps.annotation.services import open_session

        project, user = project_and_user
        session = open_session(assignment, user)

        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/sessions/{session.pk}/heartbeat/"
        resp = client.post(
            url,
            json.dumps({"active_delta": 15, "idle_delta": 0}),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["active_seconds"] == 15

        # Second heartbeat accumulates
        client.post(
            url,
            json.dumps({"active_delta": 10, "idle_delta": 5}),
            content_type="application/json",
        )
        session.refresh_from_db()
        assert session.active_seconds == 25
        assert session.idle_seconds == 5

    def test_heartbeat_with_ended_closes_session(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        from apps.annotation.services import open_session

        project, user = project_and_user
        session = open_session(assignment, user)

        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/sessions/{session.pk}/heartbeat/"
        client.post(
            url,
            json.dumps({"active_delta": 20, "idle_delta": 0, "ended": True}),
            content_type="application/json",
        )
        session.refresh_from_db()
        assert session.ended_at is not None
        assert session.active_seconds == 20

    @pytest.mark.parametrize(
        "payload",
        [
            [],
            {"active_delta": "not-a-number"},
            {"active_delta": -1},
            {"ended": "false"},
        ],
    )
    def test_invalid_payload_returns_400(self, project_and_user, assignment, payload):
        from django.test import Client

        from apps.annotation.services import open_session

        _, user = project_and_user
        session = open_session(assignment, user)
        client = Client()
        client.force_login(user)
        resp = client.post(
            f"/annotation/sessions/{session.pk}/heartbeat/",
            json.dumps(payload),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_closed_session_rejects_more_time(self, project_and_user, assignment):
        from django.test import Client

        from apps.annotation.services import close_session, open_session

        _, user = project_and_user
        session = open_session(assignment, user)
        close_session(session)
        client = Client()
        client.force_login(user)
        resp = client.post(
            f"/annotation/sessions/{session.pk}/heartbeat/",
            json.dumps({"active_delta": 10}),
            content_type="application/json",
        )
        session.refresh_from_db()
        assert resp.status_code == 409
        assert session.active_seconds == 0


# ---------------------------------------------------------------------------
# Submit flow tests (Phase 5 acceptance criterion)
# ---------------------------------------------------------------------------


class TestSubmitAnnotation:
    def test_submit_advances_status_and_closes_sessions(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.services import open_session
        from apps.projects.models import Assignment

        project, user = project_and_user
        session = open_session(assignment, user)

        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/submit/"
        resp = client.post(url)

        # Redirects to queue
        assert resp.status_code == 302
        assert "queue" in resp["Location"]

        # Assignment submitted
        assignment.refresh_from_db()
        assert assignment.status == Assignment.STATUS_SUBMITTED

        # Session closed
        session.refresh_from_db()
        assert session.ended_at is not None

    def test_active_seconds_recorded(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.services import heartbeat, open_session

        project, user = project_and_user
        session = open_session(assignment, user)
        heartbeat(session, active_delta=120, idle_delta=10)

        client = Client()
        client.login(username=user.username, password="pw")
        url = f"/annotation/{project.pk}/documents/{document.pk}/annotate/submit/"
        client.post(url)

        session.refresh_from_db()
        assert session.active_seconds == 120  # preserved after close

    def test_submitted_assignment_is_read_only(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Node
        from apps.projects.models import Assignment

        project, user = project_and_user
        assignment.graph = graph
        assignment.status = Assignment.STATUS_SUBMITTED
        assignment.save(update_fields=["graph", "status"])
        client = Client()
        client.force_login(user)

        workspace = client.get(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/"
        )
        mutation = client.post(
            f"/annotation/{project.pk}/documents/{document.pk}/annotate/nodes/",
            {"entity_type": "biotic"},
            HTTP_HX_REQUEST="true",
        )

        assert workspace.status_code == 200
        assert b"read-only" in workspace.content
        assert mutation.status_code == 403
        assert not Node.objects.filter(graph=graph).exists()


# ---------------------------------------------------------------------------
# Graph preview (vis-network partial)
# ---------------------------------------------------------------------------


class TestGraphPreviewView:
    def _url(self, project, document):
        return f"/annotation/{project.pk}/documents/{document.pk}/annotate/preview/"

    def _add_nodes_and_edge(self, graph, schema_version):
        from apps.annotation.models import Edge, Node

        subj = Node.objects.create(
            graph=graph,
            name="Buckthorn",
            category="taxon",
            data={"name": "Buckthorn", "entity_type": "taxon"},
            schema_version=schema_version,
        )
        obj = Node.objects.create(
            graph=graph,
            name="Soil nitrogen",
            category="environmental_variable",
            data={"name": "Soil nitrogen", "entity_type": "environmental_variable"},
            schema_version=schema_version,
        )
        Edge.objects.create(
            graph=graph,
            subject=subj,
            object=obj,
            predicate="causes",
            data={"predicate": "causes"},
            schema_version=schema_version,
        )
        return subj, obj

    def test_requires_login(self, document, client):
        url = f"/annotation/1/documents/{document.pk}/annotate/preview/"
        resp = client.get(url)
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_non_member_forbidden(
        self, project_and_user, document, graph, schema_version
    ):
        from django.contrib.auth import get_user_model
        from django.test import Client

        get_user_model().objects.create_user("outsider2", password="pw")
        project, _ = project_and_user
        client = Client()
        client.login(username="outsider2", password="pw")
        resp = client.get(self._url(project, document))
        assert resp.status_code == 403

    def test_unassigned_member_forbidden(
        self, project_and_user, document, graph, schema_version
    ):
        from django.test import Client

        project, user = project_and_user
        client = Client()
        client.force_login(user)
        resp = client.get(self._url(project, document))
        assert resp.status_code == 403

    def test_htmx_200_payload_present(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        project, user = project_and_user
        self._add_nodes_and_edge(graph, schema_version)
        client = Client()
        client.force_login(user)

        resp = client.get(self._url(project, document), HTTP_HX_REQUEST="true")

        assert resp.status_code == 200
        assert b'id="graph-preview-data"' in resp.content
        assert b'id="preview-network"' in resp.content
        assert b"Buckthorn" in resp.content
        assert b"Soil nitrogen" in resp.content

    def test_reflects_draft_state(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.annotation.models import Node
        from apps.projects.models import Assignment

        project, user = project_and_user
        Node.objects.create(
            graph=graph,
            name="Unsubmitted node",
            data={"name": "Unsubmitted node", "entity_type": "taxon"},
            schema_version=schema_version,
        )
        assert assignment.status != Assignment.STATUS_SUBMITTED
        client = Client()
        client.force_login(user)

        resp = client.get(self._url(project, document))
        assert resp.status_code == 200
        assert b"Unsubmitted node" in resp.content

    def test_empty_graph_warns(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        project, user = project_and_user
        client = Client()
        client.force_login(user)

        resp = client.get(self._url(project, document))
        assert resp.status_code == 200
        assert b"empty" in resp.content

    def test_readonly_viewer_allowed(
        self, project_and_user, document, assignment, graph, schema_version
    ):
        from django.test import Client

        from apps.projects.models import Assignment

        project, user = project_and_user
        assignment.graph = graph
        assignment.status = Assignment.STATUS_SUBMITTED
        assignment.save(update_fields=["graph", "status"])
        client = Client()
        client.force_login(user)

        resp = client.get(self._url(project, document))
        assert resp.status_code == 200

    def test_404_when_no_graph(
        self, project_and_user, document, assignment, schema_version
    ):
        from django.test import Client

        project, user = project_and_user
        client = Client()
        client.force_login(user)
        resp = client.get(self._url(project, document))
        assert resp.status_code == 404
