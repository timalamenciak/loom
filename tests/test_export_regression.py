"""Gold-set regression: a graph annotated through Loom's own write path must
export as YAML that validates against the schema the graph is pinned to.

See tests/regression_fixtures.py for what the fixture reproduces.
"""

import pytest

from tests.regression_fixtures import build_regression_graph

pytestmark = pytest.mark.django_db


@pytest.fixture
def schema_074(db):
    from apps.schemas.models import SchemaVersion
    from tests.schema_fixtures import frozen_schema_path

    return SchemaVersion.objects.create(
        version="0.7.4",
        linkml_yaml=frozen_schema_path("0.7.4").read_text(encoding="utf-8"),
    )


@pytest.mark.xfail(
    strict=True,
    reason="Gold-set export bugs: node_id/edge_id/span_text/source_document/"
    "schema_version_str keys the schema doesn't define (fixed in Part 2).",
)
def test_export_validates_against_pinned_schema(schema_074):
    from apps.export.validators import validate_graph

    graph = build_regression_graph(schema_074)
    is_valid, messages = validate_graph(graph)
    assert is_valid, messages
