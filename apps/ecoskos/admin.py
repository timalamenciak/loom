"""Read-only: ecoskos changes only through `import_ecoskos`, which audits it."""

from django.contrib import admin

from .models import (
    ClusterAction,
    GapCluster,
    GapFlag,
    PrototypeConcept,
    TermRequest,
    VocabRelease,
)


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(VocabRelease)
class VocabReleaseAdmin(ReadOnlyAdmin):
    list_display = [
        "version",
        "is_active",
        "concept_count",
        "generated",
        "imported_at",
        "imported_by",
    ]
    list_filter = ["is_active"]
    search_fields = ["version", "sha256", "source"]


@admin.register(PrototypeConcept)
class PrototypeConceptAdmin(ReadOnlyAdmin):
    list_display = [
        "curie",
        "label",
        "status",
        "deprecated",
        "target_ontology",
        "replaced_by",
        "last_seen_in",
    ]
    list_filter = ["status", "deprecated", "target_ontology", "last_seen_in"]
    search_fields = ["curie", "iri", "label", "definition"]


@admin.register(GapFlag)
class GapFlagAdmin(ReadOnlyAdmin):
    list_display = ["phrase", "slot_path", "origin", "status", "document", "created_at"]
    list_filter = ["status", "origin", "workflow", "project"]
    search_fields = ["phrase", "slot_path", "sentence", "key"]


@admin.register(GapCluster)
class GapClusterAdmin(ReadOnlyAdmin):
    list_display = (
        "phrase_key",
        "slot_kind",
        "status",
        "priority",
        "manual",
        "project",
    )
    list_filter = ("status", "priority", "manual", "project")
    search_fields = ("phrase_key",)


@admin.register(ClusterAction)
class ClusterActionAdmin(ReadOnlyAdmin):
    list_display = ("cluster", "action", "by", "at", "reverted_at")
    list_filter = ("action",)


@admin.register(TermRequest)
class TermRequestAdmin(ReadOnlyAdmin):
    list_display = (
        "label",
        "target_ontology",
        "requested_by",
        "requested_at",
        "issue_url",
    )
    search_fields = ("label", "definition")
