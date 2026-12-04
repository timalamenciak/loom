"""Drop what the CAMO-era apps left in an upgraded database.

The squashed 0001 migrations describe the WARP-only schema, so on a database
upgraded from camo-final the tables of the removed apps (schemas, ontology,
llm), the CAMO graph tables, the span-to-node/edge links and the columns
dropped from projects and documents are still there. This finds them by
introspection and drops them; on a new database there is nothing to find.

User data goes with them (graphs, nodes, edges, spans, LLM proposals), so this
refuses to run while any of it exists unless LOOM_CAMO_DATA_ARCHIVED is set:
archive first, as docs/upgrade-to-warp.md describes.
"""

import os

from django.db import migrations

REMOVED_APPS = ("schemas", "ontology", "llm", "export")
# Tables of the old annotation app by name: the app itself stays, and its
# WARP models must not be mistaken for CAMO ones.
CAMO_TABLES = (
    "annotation_causalgraph",
    "annotation_node",
    "annotation_edge",
    "documents_textspan_nodes",
    "documents_textspan_edges",
)
# Rows in these mean someone's work would be lost.
USER_DATA = (
    "annotation_causalgraph",
    "annotation_node",
    "annotation_edge",
    "documents_textspan",
)
# Tables whose columns are checked against the models: a column the model no
# longer has is a CAMO leftover (e.g. projects_project.active_schema_id).
CHECKED_MODELS = (
    ("projects", "Project"),
    ("projects", "Assignment"),
    ("projects", "Document"),
    ("documents", "TextSpan"),
)


def _quote(schema_editor, name):
    return schema_editor.quote_name(name)


def _rows(cursor, schema_editor, table):
    cursor.execute(f"SELECT COUNT(*) FROM {_quote(schema_editor, table)}")
    return cursor.fetchone()[0]


def leftovers(apps, schema_editor):
    """(tables to drop, {table: [columns to drop]}, {table: rows of user data})."""
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        existing = set(connection.introspection.table_names(cursor))
        tables = sorted(
            name
            for name in existing
            if name in CAMO_TABLES or name.split("_", 1)[0] in REMOVED_APPS
        )
        columns = {}
        for app_label, model_name in CHECKED_MODELS:
            model = apps.get_model(app_label, model_name)
            table = model._meta.db_table
            if table not in existing:
                continue
            wanted = {field.column for field in model._meta.local_fields}
            found = [
                column.name
                for column in connection.introspection.get_table_description(
                    cursor, table
                )
            ]
            extra = [name for name in found if name not in wanted]
            if extra:
                columns[table] = extra
        data = {}
        for table in USER_DATA + tuple(t for t in tables if t.startswith("llm_")):
            if table in existing:
                count = _rows(cursor, schema_editor, table)
                if count:
                    data[table] = count
    return tables, columns, data


def drop_camo_data(apps, schema_editor):
    tables, columns, data = leftovers(apps, schema_editor)
    if data and not os.environ.get("LOOM_CAMO_DATA_ARCHIVED"):
        listed = ", ".join(
            f"{table} ({count})" for table, count in sorted(data.items())
        )
        raise RuntimeError(
            "CAMO-era data would be deleted: "
            + listed
            + ". Archive it first (docs/upgrade-to-warp.md), then run migrate with "
            "LOOM_CAMO_DATA_ARCHIVED=1."
        )
    postgres = schema_editor.connection.vendor == "postgresql"
    cascade = " CASCADE" if postgres else ""
    with schema_editor.connection.cursor() as cursor:
        # Spans were drawn on the CAMO-era canonical text; their offsets do not
        # index the WARP workflow's text, so none is kept.
        if data.get("documents_textspan"):
            cursor.execute(f"DELETE FROM {_quote(schema_editor, 'documents_textspan')}")
        for table in tables:
            cursor.execute(
                f"DROP TABLE IF EXISTS {_quote(schema_editor, table)}{cascade}"
            )
        for table, names in columns.items():
            for name in names:
                cursor.execute(
                    f"ALTER TABLE {_quote(schema_editor, table)} "
                    f"DROP COLUMN {_quote(schema_editor, name)}{cascade}"
                )
        placeholders = ", ".join(["%s"] * len(REMOVED_APPS))
        cursor.execute(
            f"DELETE FROM django_migrations WHERE app IN ({placeholders})",
            list(REMOVED_APPS),
        )


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0001_squashed_warp"),
        ("documents", "0001_squashed_warp"),
        ("annotation", "0001_squashed_warp"),
        ("interstitial", "0001_squashed_warp"),
    ]

    operations = [
        migrations.RunPython(drop_camo_data, migrations.RunPython.noop),
    ]
