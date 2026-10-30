"""Schema-agnostic plumbing: alias resolution, CURIE prefix normalisation,
loom_ui.yaml bindings and the check_ui_config gate."""

import pytest
import yaml

from apps.schemas.bindings import build_bindings, check_bindings
from apps.schemas.schema_engine import LoomSchemaView, normalize_curie, resolve_slot
from tests.schema_fixtures import available_schemas, frozen_schema_path


class _Stub:
    def __init__(self, yaml_text, version="x"):
        self.linkml_yaml = yaml_text
        self.version = version
        self.pk = None
        self.sha256 = None


def _lsv(version: str) -> LoomSchemaView:
    path = frozen_schema_path(version)
    return LoomSchemaView(_Stub(path.read_text(encoding="utf-8"), version))


def _ui() -> dict:
    with open("config/loom_ui.yaml") as f:
        return yaml.safe_load(f)


ALIAS_SCHEMA = """
id: https://example.org/alias
name: alias
prefixes:
  linkml: https://w3id.org/linkml/
  wd: http://www.wikidata.org/entity/
imports: [linkml:types]
classes:
  CausalEdge:
    attributes:
      causal_language:
        range: string
        aliases: [claim_strength]
"""


class TestResolveSlot:
    def test_slot_name_resolves_to_itself(self):
        lsv = LoomSchemaView(_Stub(ALIAS_SCHEMA))
        assert resolve_slot(lsv, "CausalEdge", "causal_language") == "causal_language"

    def test_alias_resolves_to_the_slot(self):
        lsv = LoomSchemaView(_Stub(ALIAS_SCHEMA))
        assert resolve_slot(lsv, "CausalEdge", "claim_strength") == "causal_language"

    def test_unknown_name_and_class(self):
        lsv = LoomSchemaView(_Stub(ALIAS_SCHEMA))
        assert resolve_slot(lsv, "CausalEdge", "nope") is None
        assert resolve_slot(lsv, "Missing", "claim_strength") is None

    def test_accepts_raw_schema_view(self):
        from linkml_runtime.utils.schemaview import SchemaView

        sv = SchemaView(ALIAS_SCHEMA)
        assert resolve_slot(sv, "CausalEdge", "claim_strength") == "causal_language"

    def test_camo_080_declares_the_rename(self):
        assert (
            resolve_slot(_lsv("0.8.0"), "CausalEdge", "claim_strength")
            == "causal_language"
        )
        assert (
            resolve_slot(_lsv("0.7.4"), "CausalEdge", "claim_strength")
            == "claim_strength"
        )


class TestNormalizeCurie:
    def test_prefix_case_follows_schema(self):
        lsv = LoomSchemaView(_Stub(ALIAS_SCHEMA))
        assert normalize_curie(lsv, "WD:Q184202") == "wd:Q184202"

    def test_undeclared_prefix_and_non_curies_unchanged(self):
        lsv = LoomSchemaView(_Stub(ALIAS_SCHEMA))
        assert normalize_curie(lsv, "ELMO:1") == "ELMO:1"
        assert normalize_curie(lsv, "native grasses") == "native grasses"
        assert normalize_curie(lsv, "https://example.org/x") == "https://example.org/x"
        assert normalize_curie(lsv, 5) == 5

    def test_camo_080_wd_and_elmo(self):
        lsv = _lsv("0.8.0")
        assert normalize_curie(lsv, "WD:Q1") == "wd:Q1"
        assert normalize_curie(lsv, "ELMO:3620609") == "elmo:3620609"
        # Declared upper-case prefixes stay as declared
        assert normalize_curie(lsv, "envo:00000446") == "ENVO:00000446"


class TestBindings:
    @pytest.mark.parametrize("path", available_schemas(), ids=lambda p: p.stem)
    def test_core_roles_resolve_in_every_bundled_schema(self, path):
        version = path.stem.removeprefix("camo-")
        b = build_bindings(_lsv(version), _ui()["bindings"])
        assert b.class_for("node") and b.class_for("edge")
        assert b.slot("graph", "nodes") and b.slot("graph", "edges")
        assert b.slot("edge", "subject") and b.slot("edge", "object")

    def test_identifier_slots_come_from_the_schema(self):
        old = build_bindings(_lsv("0.4.0"), _ui()["bindings"])
        new = build_bindings(_lsv("0.8.0"), _ui()["bindings"])
        assert old.identifier("node") == "node_id"
        assert new.identifier("node") == "id"
        assert new.identifier("source_document") == "document_id"

    def test_promoted_column_follows_the_rename(self):
        assert (
            build_bindings(_lsv("0.7.4"), _ui()["bindings"]).promoted_slot(
                "claim_strength"
            )
            == "claim_strength"
        )
        assert (
            build_bindings(_lsv("0.8.0"), _ui()["bindings"]).promoted_slot(
                "claim_strength"
            )
            == "causal_language"
        )

    def test_080_bindings_check_clean(self):
        errors, notes = check_bindings(build_bindings(_lsv("0.8.0"), _ui()["bindings"]))
        assert errors == [] and notes == []

    def test_undeclared_id_prefix_is_an_error(self):
        config = dict(_ui()["bindings"])
        config["ids"] = {"node_prefix": "nodez"}
        errors, _ = check_bindings(build_bindings(_lsv("0.8.0"), config))
        assert any("nodez" in e for e in errors)


class TestUiConfigAliases:
    def test_layers_resolve_aliases_in_form_spec(self):
        lsv = _lsv("0.8.0")
        spec = lsv.form_spec(
            "CausalEdge",
            ui_layers=[{"id": "l1", "label": "L1", "slots": ["claim_strength"]}],
        )
        assert [s["name"] for s in spec[0]["slots"]] == ["causal_language"]

    def test_sidecar_has_no_drift_against_074_or_080(self):
        from apps.schemas.ui_config import check_ui_config

        for version in ("0.7.4", "0.8.0"):
            drift, _notes = check_ui_config(_lsv(version), _ui())
            assert drift == [], (version, drift)

    def test_unknown_name_is_drift_but_version_specific_is_a_note(self):
        from apps.schemas.ui_config import check_ui_config

        ui = {
            "layers": [{"id": "l1", "slots": ["claim_strength", "bogus_slot"]}],
            "ontology_routing": {"taxonomic_scope": []},
            "version_specific_slots": ["taxonomic_scope"],
        }
        drift, notes = check_ui_config(_lsv("0.8.0"), ui)
        assert len(drift) == 1 and "bogus_slot" in drift[0]
        assert any("taxonomic_scope" in n for n in notes)


class TestEnumWidgetsStoreKeys:
    def test_choices_carry_keys_and_labels_separately(self):
        spec = _lsv("0.8.0").form_spec("ContextAnnotation")
        slots = {s["name"]: s for layer in spec for s in layer["slots"]}
        scope = slots["ecosystem_scope"]
        choice = next(
            c for c in scope["choices"] if c["value"] == "temperate_subhumid_grasslands"
        )
        assert choice["label"] == "T4.5 Temperate subhumid grasslands"

    def test_binding_accepts_the_key_and_rejects_the_label(self):
        lsv = _lsv("0.8.0")
        ok = lsv.bind_form_data(
            "ContextAnnotation", {"ecosystem_scope": "temperate_subhumid_grasslands"}
        )
        assert ok.is_valid, ok.errors
        assert ok.data["ecosystem_scope"] == "temperate_subhumid_grasslands"
        bad = lsv.bind_form_data(
            "ContextAnnotation",
            {"ecosystem_scope": "T4.5 Temperate subhumid grasslands"},
        )
        assert not bad.is_valid
        assert "ecosystem_scope" in bad.errors


@pytest.mark.django_db
class TestCheckUiConfigCommand:
    def _load(self, version):
        from apps.schemas.models import SchemaVersion

        return SchemaVersion.objects.create(
            version=version,
            linkml_yaml=frozen_schema_path(version).read_text(encoding="utf-8"),
        )

    def test_passes_against_080(self):
        from io import StringIO

        from django.core.management import call_command

        self._load("0.8.0")
        out = StringIO()
        call_command("check_ui_config", "--schema-version", "0.8.0", stdout=out)
        assert "matches CAMO 0.8.0" in out.getvalue()

    def test_fails_on_an_unresolvable_sidecar_name(self, monkeypatch, tmp_path):
        from django.conf import settings
        from django.core.management import call_command
        from django.core.management.base import CommandError

        self._load("0.8.0")
        ui = _ui()
        ui["layers"][0]["slots"].append("not_a_camo_slot")
        (tmp_path / "config").mkdir()
        (tmp_path / "config" / "loom_ui.yaml").write_text(yaml.safe_dump(ui))
        monkeypatch.setattr(settings, "BASE_DIR", tmp_path)
        with pytest.raises(CommandError, match="does not match CAMO 0.8.0"):
            call_command("check_ui_config", "--schema-version", "0.8.0")

    def test_unknown_version(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match="not loaded"):
            call_command("check_ui_config", "--schema-version", "9.9.9")
