"""
Serialize a CausalGraph to a dict that conforms to the graph's pinned CAMO schema.

Nothing here names a CAMO slot. Structural roles (where nodes and edges live,
which node slot is its label, which span slot holds the text, ...) come from
loom_ui.yaml's ``bindings`` block resolved against the pinned schema
(apps/schemas/bindings.py); everything class-shaped comes from SchemaView:

- each class's identifier slot (a node's ``id`` under 0.7+/0.8, ``node_id``
  under 0.4.0) is emitted from the stored identifier;
- a slot whose range is a class with an identifier and that is not inlined is
  emitted as the referenced object's identifier (edge subject/object, and
  0.8.0's edge ``source_document`` → ``document_id``);
- multivalued slots are always lists (0.8.0 made ``comparator`` one);
- keys are resolved through ``aliases`` (``claim_strength`` → 0.8.0's
  ``causal_language``), CURIE prefixes are emitted in the schema's declared
  spelling, and values are cast to the slot range's Python type;
- output is closed-world: a key the class doesn't define is dropped, and
  every drop is reported in the export messages so no data vanishes silently.

Provenance (including SHA-256) is computed separately by build_provenance();
build_export() ties serialization, provenance and validation together.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone

import yaml
from django.db.models import Prefetch

from loom import __version__

EXPORTER_VERSION = f"loom-{__version__}"

_INTEGER_RANGES = {"integer", "int"}
_FLOAT_RANGES = {"float", "double", "decimal"}
_BOOLEAN_RANGES = {"boolean", "bool"}
# LinkML type bases whose values are CURIEs (prefix spelling is normalised)
_CURIE_TYPE_BASES = {"URIorCURIE", "Curie"}


def _cast(slot_name: str, value, slot_ranges: dict[str, str] | None = None):
    """Return value cast to the schema-correct Python type for *slot_name*."""
    return _cast_range((slot_ranges or {}).get(slot_name, ""), value)


def _cast_range(slot_range: str, value):
    if value is None or value == "":
        return None
    if slot_range in _INTEGER_RANGES:
        try:
            return int(value)
        except (ValueError, TypeError):
            return value
    if slot_range in _FLOAT_RANGES:
        try:
            return float(value)
        except (ValueError, TypeError):
            return value
    if slot_range in _BOOLEAN_RANGES:
        if isinstance(value, bool):
            return value
        normalized = str(value).strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return value


def _clean(d: dict, slot_ranges: dict[str, str] | None = None) -> dict:
    """Strip None/empty-string values recursively; cast numeric fields by slot name."""
    out: dict = {}
    for k, v in d.items():
        if isinstance(v, dict):
            cleaned = _clean(v, slot_ranges)
            if cleaned:
                out[k] = cleaned
        elif isinstance(v, list):
            cleaned_list = []
            for item in v:
                if isinstance(item, dict):
                    nested = _clean(item, slot_ranges)
                    if nested:
                        cleaned_list.append(nested)
                else:
                    casted = _cast(k, item, slot_ranges)
                    if casted is not None and casted != "":
                        cleaned_list.append(casted)
            if cleaned_list:
                out[k] = cleaned_list
        else:
            casted = _cast(k, v, slot_ranges)
            if casted is not None and casted != "":
                out[k] = casted
    return out


def _is_empty(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


@dataclass
class ExportReport:
    """Messages produced while serializing. *errors* make the export
    invalid; *warnings* (e.g. a dropped key) are shown but don't."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Text layers the exported span offsets index into (recorded in provenance)
    text_layers: list[str] = field(default_factory=list)


class _GraphSerializer:
    def __init__(self, graph, report: ExportReport):
        from apps.schemas.bindings import get_bindings

        self.graph = graph
        self.report = report
        self.b = get_bindings(graph.schema_version)
        self.lsv = self.b.lsv
        self.sv = self.lsv.schema_view
        self.version = graph.schema_version.version
        self._layers: dict[str, str | None] = {}
        self.layers_used: set[str] = set()

    # ── generic, schema-driven conversion ──────────────────────────────────

    def conform(self, class_name: str, data: dict, where: str) -> dict:
        """Closed-world copy of *data* as an instance of *class_name*."""
        slots = self.lsv.induced_slots(class_name)
        out: dict = {}
        for key, value in data.items():
            name = self.lsv.resolve_slot(class_name, key)
            if name is None:
                if not _is_empty(value):
                    self.report.warnings.append(
                        f"{where}: dropped {key!r} — not a slot of {class_name} "
                        f"in CAMO {self.version} (value: {value!r})."
                    )
                continue
            if name != key and name in data:
                if not _is_empty(value) and value != data[name]:
                    self.report.warnings.append(
                        f"{where}: dropped {key!r} ({value!r}) — superseded by "
                        f"{name!r} ({data[name]!r})."
                    )
                continue
            conformed = self.value(slots[name], value, f"{where}.{name}")
            if not _is_empty(conformed):
                out[name] = conformed
        return {name: out[name] for name in slots if name in out}

    def value(self, slot, value, where: str):
        range_class = self.sv.get_class(slot.range or "")
        items = value if isinstance(value, list) else [value]
        converted: list = []
        if range_class is not None:
            id_slot = self.lsv.identifier_slot(range_class.name)
            inlined = bool(slot.inlined or slot.inlined_as_list)
            for index, item in enumerate(items):
                if id_slot and not inlined:
                    ref = item.get(id_slot) if isinstance(item, dict) else item
                    if _is_empty(ref):
                        self.report.warnings.append(
                            f"{where}: dropped a reference with no {id_slot!r}."
                        )
                    else:
                        converted.append(ref)
                elif isinstance(item, dict):
                    nested = self.conform(
                        range_class.name,
                        item,
                        f"{where}[{index}]" if slot.multivalued else where,
                    )
                    if nested:
                        converted.append(nested)
                elif not _is_empty(item):
                    self.report.warnings.append(
                        f"{where}: dropped {item!r} — expected a {range_class.name}."
                    )
        else:
            rng = (slot.range or "").lower()
            ranges = [slot.range] + [e.range for e in (slot.any_of or [])]
            curie = any(self.is_curie_type(r) for r in ranges if r)
            for item in items:
                cast = _cast_range(rng, item)
                if curie:
                    cast = self.curie(cast)
                if not _is_empty(cast):
                    converted.append(cast)
        if slot.multivalued:
            return converted
        if not converted:
            return None
        return converted[0] if len(converted) == 1 else converted

    def is_curie_type(self, range_name: str) -> bool:
        typ = self.sv.get_type(range_name)
        return typ is not None and str(typ.base) in _CURIE_TYPE_BASES

    def curie(self, value):
        from apps.schemas.schema_engine import normalize_curie

        return normalize_curie(self.lsv, value)

    # ── Loom records → raw dicts ───────────────────────────────────────────

    def layer(self, text_source: str) -> str | None:
        from apps.documents.services import span_text_layer

        if text_source not in self._layers:
            self._layers[text_source] = span_text_layer(
                self.graph.document, text_source
            )
        return self._layers[text_source]

    def spans(self, entity, where: str) -> list[dict]:
        """Linked TextSpan rows as span dicts (bindings ``span``). Offsets are
        emitted only for a span anchored in a text layer whose
        ``layer[start:end]`` is exactly its text; otherwise text only."""
        from apps.documents.services import span_matches_layer

        text_slot = self.b.slot("span", "excerpt")
        start_slot = self.b.slot("span", "offset_start")
        end_slot = self.b.slot("span", "offset_end")
        out = []
        # Ordering is already baked into the Prefetch queryset in serialize_graph()
        # — re-ordering here would bypass the prefetch cache and issue a query per node/edge.
        for s in entity.spans.all():
            span: dict = {}
            if text_slot:
                span[text_slot] = s.text
            layer = self.layer(s.text_source)
            if span_matches_layer(s, layer):
                self.layers_used.add(s.text_source)
                if start_slot:
                    span[start_slot] = s.start_char
                if end_slot:
                    span[end_slot] = s.end_char
            elif layer is not None:
                self.report.warnings.append(
                    f"{where}: span {s.pk} offsets [{s.start_char}:{s.end_char}] do "
                    f"not index its text in {s.text_source}; exported without offsets."
                )
            if span:
                out.append(span)
        return out

    def _annotator(self, raw: dict, section: str) -> None:
        from apps.annotation.services import ANNOTATOR_KEY, normalize_annotator

        slot = self.b.slot(section, "annotator_id")
        if ANNOTATOR_KEY in raw:
            value = normalize_annotator(raw.pop(ANNOTATOR_KEY))
            raw[slot or ANNOTATOR_KEY] = value

    def node(self, node) -> dict:
        raw = dict(node.data)
        label = self.b.slot("node", "display_name")
        if label:
            raw[label] = node.name
        id_slot = self.b.identifier("node")
        identifier = self.node_identifier(node)
        if id_slot:
            raw[id_slot] = identifier
        self._annotator(raw, "node")
        spans_slot = self.b.slot("node", "grounding")
        if spans_slot:
            # DB-linked spans are authoritative; replace any JSONB spans
            spans = self.spans(node, f"node {identifier}")
            if spans:
                raw[spans_slot] = spans
        return self.conform(self.b.class_for("node"), raw, f"node {identifier}")

    def node_identifier(self, node) -> str:
        id_slot = self.b.identifier("node")
        stored = node.data.get(id_slot) if id_slot else None
        return self.curie(stored or node.node_id)

    def edge(self, edge, node_ids: dict, document_ref) -> dict:
        raw = dict(edge.data)
        id_slot = self.b.identifier("edge")
        identifier = (edge.data.get(id_slot) if id_slot else None) or edge.edge_id
        if id_slot:
            raw[id_slot] = identifier
        for role, node_pk in (("cause", edge.subject_id), ("effect", edge.object_id)):
            slot = self.b.slot("edge", role)
            if slot:
                raw[slot] = node_ids[node_pk]
        # DB-promoted columns win over the JSONB copy
        for column in self.b.roles.get("promoted", {}):
            slot = self.b.promoted_slot(column)
            value = getattr(edge, column, "")
            if slot and value:
                raw[slot] = value
        self._annotator(raw, "edge")
        sd_slot = self.b.slot("edge", "document_ref")
        if sd_slot and document_ref is not None:
            raw[sd_slot] = document_ref
        spans_slot = self.b.slot("edge", "grounding")
        if spans_slot:
            spans = self.spans(edge, f"edge {identifier}")
            if spans:
                raw[spans_slot] = spans
        return self.conform(self.b.class_for("edge"), raw, f"edge {identifier}")

    def source_document(self) -> dict | None:
        """The graph's SourceDocument: Document bibliographic fields
        (bindings ``document``), overridden by annotator-saved data,
        with the identifier slot (0.8.0 ``document_id``) derived from the DOI
        or a stable local id."""
        class_name = self.b.class_for("document")
        if not class_name:
            return None
        document = self.graph.document
        raw: dict = {}
        for field_name in self.b.section_config("document"):
            slot = self.b.slot("document", field_name)
            value = getattr(document, field_name, None)
            if slot and not _is_empty(value):
                raw[slot] = list(value) if isinstance(value, (list, tuple)) else value
        raw.update(self.graph.source_document or {})
        id_slot = self.b.identifier("document")
        if id_slot and _is_empty(raw.get(id_slot)):
            raw[id_slot] = document_id(document, self.b)
        return self.conform(class_name, raw, "source document")

    def check_unique(self, records: list[dict], section: str) -> None:
        id_slot = self.b.identifier(section)
        if not id_slot:
            return
        seen: dict[str, int] = {}
        for record in records:
            value = record.get(id_slot)
            if value is not None:
                seen[value] = seen.get(value, 0) + 1
        for value, count in seen.items():
            if count > 1:
                self.report.errors.append(
                    f"{count} {section}s share the identifier {value!r}; identifiers "
                    "must be unique within a graph (run migrate_graph --report to "
                    "propose new ids)."
                )


def document_id(document, bindings) -> str:
    """``<document_prefix>:<DOI>`` (bindings ``ids``) when the document has a
    DOI, else a stable local id."""
    ids = bindings.section_config("ids")
    if document.doi and ids.get("document_prefix"):
        return f"{ids['document_prefix']}:{document.doi}"
    return ids.get("local_document", "loom-document-{pk}").format(pk=document.pk)


def serialize_graph(graph, report: ExportReport | None = None) -> dict:
    """
    Return a dict for *graph* that conforms to its pinned schema.

    Does not include provenance — caller adds it with build_provenance() after
    serializing to YAML and computing the SHA-256. Pass *report* to collect
    the export messages (dropped keys, unanchored spans, duplicate ids).
    """
    from apps.documents.models import TextSpan

    report = report if report is not None else ExportReport()
    ser = _GraphSerializer(graph, report)
    b = ser.b
    # Model Meta.ordering gives deterministic output (spans by offset, nodes
    # by name, edges newest first) without naming fields here.
    span_prefetch = Prefetch("spans", queryset=TextSpan.objects.all())

    db_nodes = list(graph.nodes.prefetch_related(span_prefetch))
    node_ids = {n.pk: ser.node_identifier(n) for n in db_nodes}
    nodes = [ser.node(n) for n in db_nodes]

    # Each edge carries it too when the schema has an edge-level slot:
    # value() turns it into the document id where that slot is a reference
    # (0.8.0) and keeps the inlined dict where it isn't (0.7.x).
    source_document = ser.source_document()
    edges = [
        ser.edge(e, node_ids, source_document)
        for e in graph.edges.prefetch_related(span_prefetch)
    ]
    ser.check_unique(nodes, "node")
    ser.check_unique(edges, "edge")

    out: dict = {}
    graph_id_slot = b.identifier("graph")
    if graph_id_slot:
        out[graph_id_slot] = str(graph.pk)
    version_slot = b.slot("graph", "version_tag")
    if version_slot:
        out[version_slot] = graph.schema_version.version
    sds_slot = b.slot("graph", "document_list")
    if sds_slot and source_document:
        multivalued = b.lsv.induced_slots(b.graph_class)[sds_slot].multivalued
        out[sds_slot] = [source_document] if multivalued else source_document
    out[b.slot("graph", "node_list")] = nodes
    out[b.slot("graph", "edge_list")] = edges
    report.text_layers = sorted(ser.layers_used)
    return out


def build_provenance(
    graph,
    yaml_bytes: bytes,
    *,
    ontology_snapshot_id: str | None = None,
    text_layers: list[str] | None = None,
) -> dict:
    """
    Build the GraphProvenance dict: only slots the pinned schema's
    GraphProvenance defines (bindings ``record``) are filled.

    SHA-256 is computed over yaml_bytes — the caller passes the serialized YAML
    produced *before* provenance is embedded, so the hash is reproducible.
    """
    from apps.documents.services import span_text_layer, text_layer_sha256
    from apps.schemas.bindings import get_bindings

    b = get_bindings(graph.schema_version)
    if ontology_snapshot_id is None:
        snapshot = getattr(graph, "ontology_snapshot", None)
        if snapshot:
            fingerprint = snapshot.manifest_sha256 or f"legacy-{snapshot.pk}"
            ontology_snapshot_id = f"snapshot-{snapshot.pk}:{fingerprint}"
        else:
            ontology_snapshot_id = "none"
        # Terms picked from live sources (TS4NFDI, Wikidata) aren't in the
        # snapshot; fingerprint the project's persisted picks alongside it.
        from apps.ontology.adhoc import picks_fingerprint

        ontology_snapshot_id += f";picks:{picks_fingerprint(graph.document.project)}"
    layer_note = "; ".join(
        f"loom text layer {source} sha256:"
        f"{text_layer_sha256(span_text_layer(graph.document, source) or '')}"
        for source in text_layers or []
    )
    # Keyed by Loom's own value names; loom_ui.yaml binds each to a slot.
    values = {
        "loom_version": EXPORTER_VERSION,
        "output_sha256": hashlib.sha256(yaml_bytes).hexdigest(),
        "export_time": datetime.now(tz=timezone.utc).isoformat(),
        "ontology_snapshot": ontology_snapshot_id,
        "camo_version": graph.schema_version.version,
        "text_layers": layer_note,
    }
    out = {}
    for key, value in values.items():
        slot = b.slot("record", key)
        if slot and not _is_empty(value):
            out[slot] = value
    return out


@dataclass
class ExportResult:
    data: dict
    yaml: str
    sha256: str
    is_valid: bool
    messages: list[str]


def build_export(graph, *, validate: bool = True) -> ExportResult:
    """Serialize, fingerprint, embed provenance and (by default) validate
    *graph* against its pinned schema — the one export pipeline shared by the
    export views, ``export_graph`` and ``validate_graph``.

    *messages* lists serializer errors, then LinkML's messages, then
    serializer warnings (dropped keys etc.). *is_valid* requires both a clean
    LinkML report and no serializer errors.
    """
    from apps.export.validators import validate_graph_data

    report = ExportReport()
    data = serialize_graph(graph, report)
    pre_yaml = yaml.safe_dump(data, allow_unicode=True, sort_keys=True)
    sha256 = hashlib.sha256(pre_yaml.encode()).hexdigest()
    provenance_slot = get_provenance_slot(graph)
    if provenance_slot:
        data[provenance_slot] = build_provenance(
            graph, pre_yaml.encode(), text_layers=report.text_layers
        )
    final_yaml = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    is_valid, messages = True, []
    if validate:
        linkml_ok, linkml_messages = validate_graph_data(
            data, graph.schema_version.linkml_yaml
        )
        is_valid = linkml_ok and not report.errors
        messages = report.errors + linkml_messages + report.warnings
    else:
        messages = report.errors + report.warnings
    return ExportResult(data, final_yaml, sha256, is_valid, messages)


def get_provenance_slot(graph) -> str | None:
    from apps.schemas.bindings import get_bindings

    return get_bindings(graph.schema_version).slot("graph", "record")
