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


def test_export_validates_against_pinned_schema(schema_074):
    from apps.export.validators import validate_graph

    graph = build_regression_graph(schema_074)
    is_valid, messages = validate_graph(graph)
    assert is_valid, messages


def test_regression_graph_ids_are_unique_and_not_the_entity_term(schema_074):
    from apps.export.serializer import serialize_graph
    from tests.regression_fixtures import SHARED_QID

    data = serialize_graph(build_regression_graph(schema_074))
    ids = [n["id"] for n in data["nodes"]]
    assert len(set(ids)) == 2
    assert SHARED_QID not in ids
