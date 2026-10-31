"""Export against each graph's pinned schema (CAMO 0.8.0 upgrade brief, Part 2).

Golden export parametrised over every bundled schema, plus the unit checks:
distinct node ids for a shared entity term, annotator pattern, alias
resolution, document_id references, node spans using the bound text slot,
closed-world drops reported, and span offsets that index their text.
"""

import re

import pytest

from tests.export_fixtures import TEXT, build_minimal_graph
from tests.schema_fixtures import available_schemas, frozen_schema_path

pytestmark = pytest.mark.django_db


def _load(version: str):
    from apps.schemas.models import SchemaVersion

    return SchemaVersion.objects.create(
        version=version,
        linkml_yaml=frozen_schema_path(version).read_text(encoding="utf-8"),
    )


@pytest.fixture
def schema_080(db):
    return _load("0.8.0")


@pytest.fixture
def graph_080(schema_080):
    return build_minimal_graph(schema_080, orcid="0000-0002-1825-0097")


@pytest.mark.parametrize("path", available_schemas(), ids=lambda p: p.stem)
def test_golden_export_validates_against_every_bundled_schema(path):
    """Loom's schema agnosticism is tested, not assumed: a graph built under
    each bundled version exports as YAML the real LinkML validator accepts
    against that same version."""
    from apps.export.serializer import build_export

    version = path.stem.removeprefix("camo-")
    graph = build_minimal_graph(_load(version))
    export = build_export(graph)
    assert export.is_valid, export.messages


class TestIdentifiers:
    def test_nodes_sharing_an_entity_term_get_distinct_ids(self, schema_080):
        from apps.annotation.services import create_node
        from apps.export.serializer import serialize_graph

        graph = build_minimal_graph(schema_080)
        for name in ("Bison grazing", "Bison abundance"):
            create_node(
                graph,
                {"name": name, "entity_type": "taxon", "entity_term": "WD:Q184202"},
                actor=graph.annotator,
            )
        ids = [n["id"] for n in serialize_graph(graph)["nodes"]]
        assert len(ids) == len(set(ids))
        assert all(i.startswith("node:fixture2020_") for i in ids)

    def test_same_name_gets_a_suffix(self, schema_080):
        from apps.annotation.services import create_node

        graph = build_minimal_graph(schema_080)
        a = create_node(graph, {"name": "Fire", "entity_term": "x"})
        b = create_node(graph, {"name": "Fire", "entity_term": "x"})
        assert a.node_id == "node:fixture2020_fire"
        assert b.node_id == "node:fixture2020_fire_2"
        assert a.data["id"] == a.node_id

    def test_explicit_duplicate_id_is_refused(self, schema_080):
        from apps.annotation.services import DuplicateNodeIdError, create_node

        graph = build_minimal_graph(schema_080)
        taken = graph.nodes.first().node_id
        with pytest.raises(DuplicateNodeIdError):
            create_node(graph, {"name": "X", "entity_term": "x", "id": taken})

    def test_duplicate_stored_ids_make_the_export_invalid(self, graph_080):
        from apps.export.serializer import build_export

        first, second = graph_080.nodes.all()[:2]
        second.data["id"] = first.data["id"]
        second.save(update_fields=["data"])
        export = build_export(graph_080)
        assert not export.is_valid
        assert any("share the identifier" in m for m in export.messages)

    def test_edges_reference_node_identifiers(self, graph_080):
        from apps.export.serializer import serialize_graph

        data = serialize_graph(graph_080)
        node_ids = {n["id"] for n in data["nodes"]}
        edge = data["edges"][0]
        assert {edge["subject"], edge["object"]} <= node_ids
        assert "edge_id" not in edge and "node_id" not in data["nodes"][0]
        assert edge["id"].startswith("causal_mosaic:edge_")


class TestAnnotator:
    PATTERN = re.compile(
        r"^(orcid:\d{4}-\d{4}-\d{4}-\d{3}[\dX]|camo_agent:[A-Za-z0-9._-]+)$"
    )

    def test_orcid_user(self, graph_080):
        from apps.export.serializer import serialize_graph

        data = serialize_graph(graph_080)
        values = {r["annotator"] for r in data["nodes"] + data["edges"]}
        assert values == {"orcid:0000-0002-1825-0097"}

    def test_user_without_orcid_is_a_camo_agent(self, schema_080):
        from apps.export.serializer import serialize_graph

        graph = build_minimal_graph(schema_080, username="jam student")
        data = serialize_graph(graph)
        values = {r["annotator"] for r in data["nodes"] + data["edges"]}
        assert values == {"camo_agent:loom-user-jam-student"}
        assert all(self.PATTERN.match(v) for v in values)

    def test_llm_proposer_is_a_camo_agent(self, graph_080):
        from apps.annotation.models import Node
        from apps.annotation.services import create_node

        node = create_node(
            graph_080,
            {"name": "Proposed", "entity_term": "x"},
            origin=Node.ORIGIN_LLM_PROPOSED,
            agent="claude-opus-5-5",
        )
        assert node.data["annotator"] == "camo_agent:claude-opus-5-5"

    @pytest.mark.parametrize(
        "legacy, expected",
        [
            ("0000-0002-1825-0097", "orcid:0000-0002-1825-0097"),
            ("https://orcid.org/0000-0002-1825-0097", "orcid:0000-0002-1825-0097"),
            ("user:jam", "camo_agent:loom-user-jam"),
            ("orcid:0000-0002-1825-0097", "orcid:0000-0002-1825-0097"),
        ],
    )
    def test_legacy_values_are_normalised(self, legacy, expected):
        from apps.annotation.services import normalize_annotator

        assert normalize_annotator(legacy) == expected

    def test_a_value_breaking_the_pattern_fails_validation(self, graph_080):
        from apps.export.serializer import build_export

        node = graph_080.nodes.first()
        node.data["annotator"] = "somebody"
        node.save(update_fields=["data"])
        export = build_export(graph_080)
        assert not export.is_valid
        assert any("annotator" in m for m in export.messages)


class TestAliases:
    def test_claim_strength_is_read_and_written_as_causal_language(self, graph_080):
        from apps.annotation.services import update_edge
        from apps.export.serializer import serialize_graph
        from apps.schemas.schema_engine import get_schema_view

        edge = graph_080.edges.first()
        lsv = get_schema_view(graph_080.schema_version)
        bound = lsv.bind_form_data(
            "CausalEdge",
            {
                "predicate": "causes",
                "claim_strength": "direct_causal",
                "philosophical_accounts": "counterfactual",
            },
            excluded_slots={"subject", "object", "source_spans", "id"},
        )
        assert bound.is_valid, bound.errors
        assert bound.data["causal_language"] == "direct_causal"
        assert "claim_strength" not in bound.data
        update_edge(edge, bound.data, actor=graph_080.annotator)
        edge.refresh_from_db()
        assert edge.claim_strength == "direct_causal"  # promoted column

        exported = serialize_graph(graph_080)["edges"][0]
        assert exported["causal_language"] == "direct_causal"
        assert "claim_strength" not in exported

    def test_stored_alias_key_is_exported_under_the_slot_name(self, graph_080):
        from apps.export.serializer import ExportReport, serialize_graph

        edge = graph_080.edges.first()
        edge.data.pop("causal_language", None)
        edge.data["claim_strength"] = "uncertain_causal"
        edge.claim_strength = ""
        edge.save()
        report = ExportReport()
        exported = serialize_graph(graph_080, report)["edges"][0]
        assert exported["causal_language"] == "uncertain_causal"


class TestSourceDocument:
    def test_graph_lists_source_documents_and_edges_reference_them(self, graph_080):
        from apps.export.serializer import serialize_graph

        data = serialize_graph(graph_080)
        assert "source_document" not in data
        (sd,) = data["source_documents"]
        assert sd["document_id"] == "doi:10.5555/fixture.2020"
        assert sd["title"] == "Fire and forbs"
        assert data["edges"][0]["source_document"] == "doi:10.5555/fixture.2020"

    def test_no_doi_uses_a_stable_local_id(self, graph_080):
        from apps.export.serializer import serialize_graph

        graph_080.document.doi = ""
        graph_080.document.save(update_fields=["doi"])
        data = serialize_graph(graph_080)
        expected = f"loom-document-{graph_080.document.pk}"
        assert data["source_documents"][0]["document_id"] == expected
        assert data["edges"][0]["source_document"] == expected

    def test_074_inlines_the_source_document_on_edges(self):
        from apps.export.serializer import serialize_graph

        graph = build_minimal_graph(_load("0.7.4"))
        data = serialize_graph(graph)
        assert "source_documents" not in data
        assert data["edges"][0]["source_document"]["title"] == "Fire and forbs"


class TestSpansAndProvenance:
    def test_node_and_edge_spans_use_the_bound_text_slot(self, graph_080):
        from apps.export.serializer import serialize_graph

        data = serialize_graph(graph_080)
        expected = {"text": TEXT[: TEXT.index(" in ")], "start_char": 0}
        for record in (data["nodes"][0], data["edges"][0]):
            (span,) = record["source_spans"]
            assert "span_text" not in span
            assert {k: span[k] for k in expected} == expected
            assert TEXT[span["start_char"] : span["end_char"]] == span["text"]

    def test_free_text_span_exports_text_without_offsets(self, graph_080):
        from apps.documents.services import create_span
        from apps.export.serializer import serialize_graph

        span = create_span(
            graph_080.document,
            0,
            9,
            created_by=graph_080.annotator,
            text_source="free_text",
            text="typed bit",
        )
        span.nodes.add(graph_080.nodes.first())
        data = serialize_graph(graph_080)
        node = next(n for n in data["nodes"] if len(n.get("source_spans", [])) == 2)
        assert {"text": "typed bit"} in node["source_spans"]

    def test_drifted_anchored_span_loses_offsets_with_a_warning(self, graph_080):
        from apps.documents.models import TextSpan
        from apps.export.serializer import ExportReport, serialize_graph

        TextSpan.objects.filter(document=graph_080.document).update(text="tampered")
        report = ExportReport()
        data = serialize_graph(graph_080, report)
        assert data["nodes"][0]["source_spans"] == [{"text": "tampered"}]
        assert any("do not index its text" in w for w in report.warnings)

    def test_provenance_records_version_and_text_layer(self, graph_080):
        import hashlib

        from apps.export.serializer import build_export

        export = build_export(graph_080)
        assert export.data["schema_version"] == "0.8.0"
        prov = export.data["provenance"]
        assert "schema_version_str" not in prov
        assert prov["causal_mosaic_version"] == "0.8.0"
        assert prov["export_sha256"] == export.sha256
        layer_sha = hashlib.sha256(TEXT.encode()).hexdigest()
        assert (
            prov["source_corpus"]
            == f"loom text layer canonical_text sha256:{layer_sha}"
        )

    def test_create_span_refuses_text_that_does_not_match_the_layer(self, graph_080):
        from apps.documents.services import create_span

        with pytest.raises(ValueError, match="does not match"):
            create_span(graph_080.document, 0, 4, text="Fire")
        span = create_span(graph_080.document, 0, 4)
        assert span.text == "Pres"


class TestClosedWorld:
    def test_unknown_keys_are_dropped_and_reported(self, graph_080):
        from apps.export.serializer import build_export

        node = graph_080.nodes.first()
        node.data["taxonomic_scope"] = ["wd:Q1"]
        node.save(update_fields=["data"])
        export = build_export(graph_080)
        assert export.is_valid, export.messages
        assert all("taxonomic_scope" not in n for n in export.data["nodes"])
        assert any("dropped 'taxonomic_scope'" in m for m in export.messages)

    def test_curie_prefixes_are_emitted_as_declared(self, graph_080):
        from apps.export.serializer import serialize_graph

        node = graph_080.nodes.first()
        node.data["entity_term"] = "WD:Q184202"
        node.save(update_fields=["data"])
        terms = {n["entity_term"] for n in serialize_graph(graph_080)["nodes"]}
        assert "wd:Q184202" in terms

    def test_multivalued_slot_is_always_a_list(self, graph_080):
        from apps.export.serializer import serialize_graph

        edge = graph_080.edges.first()
        edge.data["comparator"] = {"comparator_type": "not_reported"}
        edge.save(update_fields=["data"])
        exported = serialize_graph(graph_080)["edges"][0]
        assert exported["comparator"] == [{"comparator_type": "not_reported"}]


def test_export_page_for_080_graph(graph_080):
    from django.test import Client

    from apps.projects.models import ProjectMembership

    ProjectMembership.objects.create(
        project=graph_080.document.project, user=graph_080.annotator, role="annotator"
    )
    client = Client()
    client.force_login(graph_080.annotator)
    resp = client.get(f"/export/graphs/{graph_080.pk}/")
    assert resp.status_code == 200
    assert resp.context["is_valid"], resp.context["validation_messages"]
    assert resp.context["language_label"] == "Causal language"
    assert "data-yaml-preview" in resp.content.decode()
