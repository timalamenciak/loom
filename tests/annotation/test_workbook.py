"""A manual annotation to a workbook and back (apps/annotation/workbook.py)."""

from __future__ import annotations

import io

import pytest
from django.urls import reverse

from apps.annotation import services, workbook
from apps.annotation.models import Statement
from apps.audit.models import AuditEvent
from tests.annotation.conftest import assign, span

pytestmark = pytest.mark.django_db


def annotate(aset, user):
    from apps.warp.core import warp_identifiers

    templates = warp_identifiers.node_templates(services.schema_of(aset))
    template_id = next(k for k, t in templates.items() if len(t.get("vars") or []) == 1)
    var = templates[template_id]["vars"][0]["name"]
    a = services.create_node(
        aset, user, {"name": "nitrogen addition", "entity_term": "TODO:n"}
    )
    b = services.create_node(
        aset,
        user,
        {
            "name": "grass population",
            "entity_term": "TODO:grass",
            "definition__template": template_id,
            "definition__fillers__0__var": var,
            "definition__fillers__0__value": "TODO:grass",
        },
        [span(aset, user, "grass biomass").pk],
    )
    services.create_record(aset, user, "agents", {"name": "A field team"})
    return services.create_statement(
        aset,
        user,
        "causal",
        {
            "subject": a.handle,
            "predicate": "causes",
            "object": b.handle,
            "scope": "prototypical",
            "negated": "true",
            "place__0": "TODO:california",
            "place__1": "TODO:oregon",
            "context__geographic_scope": "temperate grasslands",
            "comparator__0__comparator_description": "unfertilised plots",
        },
        [span(aset, user, "Nitrogen addition increased").pk],
    )


def shape(aset):
    """The set's content with its own handles replaced by order."""
    names = {n.handle: f"n{i}" for i, n in enumerate(aset.nodes.all())}

    def rename(value):
        return names.get(value, value) if isinstance(value, str) else value

    return {
        "nodes": [
            (n.name, n.record, n.definition and n.definition["fillers"])
            for n in aset.nodes.all()
        ],
        "records": [(r.collection, r.record) for r in aset.records.all()],
        "statements": [
            (
                s.group,
                {k: rename(v) for k, v in s.record.items()},
                [x.text for x in s.spans.all()],
            )
            for s in aset.statements.all()
        ],
    }


def test_a_workbook_moves_an_annotation_whole(project, document, people, aset):
    annotate(aset, people["annie"])
    content, name = workbook.export(aset)
    assert name.endswith(".xlsx")
    other = services.open_set(assign(project, document, people, "bert"), people["bert"])
    planned = workbook.plan(other, content)
    assert planned["ok"], planned
    assert planned["counts"] == {"add": 4, "update": 0}
    workbook.apply(other, people["bert"], content)
    assert shape(other) == shape(aset)
    assert set(other.statements.values_list("status", flat=True)) == {"draft"}
    event = AuditEvent.objects.get(action="annotation.import")
    assert event.diff["sha256"] == planned["sha256"] and len(event.diff["rows"]) == 4


def test_reimporting_updates_rather_than_duplicates(aset, people):
    annotate(aset, people["annie"])
    content, _ = workbook.export(aset)
    planned = workbook.plan(aset, content)
    assert planned["counts"] == {"add": 0, "update": 4}
    workbook.apply(aset, people["annie"], content)
    assert aset.statements.count() == 1 and aset.nodes.count() == 2


def edited(content: bytes, sheet: str, row: int, column: str, value) -> bytes:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(content))
    page = book[sheet]
    header = [c.value for c in page[1]]
    page.cell(row=row, column=header.index(column) + 1, value=value)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_a_bad_row_stops_the_whole_import(project, document, people, aset):
    annotate(aset, people["annie"])
    content, _ = workbook.export(aset)
    content = edited(content, "causal", 2, "predicate", "befriends")
    content = edited(content, "causal", 2, "passage", "words the paper does not have")
    other = services.open_set(assign(project, document, people, "bert"), people["bert"])
    planned = workbook.plan(other, content)
    assert not planned["ok"]
    (row,) = [r for r in planned["rows"] if r["kind"] == "group"]
    assert any("predicate" in p for p in row["problems"])
    assert any("passage not found" in p for p in row["problems"])
    with pytest.raises(workbook.ImportRefused):
        workbook.apply(other, people["bert"], content)
    assert (
        not other.nodes.exists()
        and not Statement.objects.filter(annotation_set=other).exists()
    )


def test_not_a_loom_workbook(aset):
    planned = workbook.plan(aset, b"not a workbook")
    assert not planned["ok"] and "not a workbook" in planned["problems"][0]


def test_upload_check_then_import(
    client, project, document, people, aset, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    annotate(aset, people["annie"])
    content, _ = workbook.export(aset)
    other = services.open_set(assign(project, document, people, "bert"), people["bert"])
    client.force_login(people["bert"])
    upload = io.BytesIO(content)
    upload.name = "mine.xlsx"
    page = client.post(
        reverse("annotation-workbook-import", args=[other.pk]), {"workbook": upload}
    )
    assert page.status_code == 200
    sha = page.context["plan"]["sha256"]
    done = client.post(
        reverse("annotation-workbook-apply", args=[other.pk]), {"sha256": sha}
    )
    assert done.status_code == 302 and other.statements.count() == 1
    exported = client.get(reverse("annotation-workbook", args=[other.pk]))
    assert exported.status_code == 200 and exported.content[:2] == b"PK"
