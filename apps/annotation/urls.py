from django.urls import path

from apps.annotation import views

S = "sets/<int:set_pk>/"

urlpatterns = [
    path(
        "<int:pk>/documents/<int:doc_pk>/annotate/",
        views.AnnotateView.as_view(),
        name="annotate",
    ),
    path(
        "<int:pk>/documents/<int:doc_pk>/review/",
        views.ReviewDocumentView.as_view(),
        name="review-document",
    ),
    path(S + "panel/", views.PanelView.as_view(), name="annotation-panel"),
    path(
        S + "statements/new/<str:group>/",
        views.StatementFormView.as_view(),
        name="annotation-statement-new",
    ),
    path(
        S + "statements/<int:pk>/",
        views.StatementFormView.as_view(),
        name="annotation-statement",
    ),
    path(
        S + "statements/<int:pk>/delete/",
        views.StatementDeleteView.as_view(),
        name="annotation-statement-delete",
    ),
    path(
        S + "statements/<int:pk>/status/",
        views.StatementStatusView.as_view(),
        name="annotation-statement-status",
    ),
    path(
        S + "statements/<int:pk>/check/",
        views.StatementCheckView.as_view(),
        name="annotation-statement-check",
    ),
    path(S + "nodes/new/", views.NodeFormView.as_view(), name="annotation-node-new"),
    path(S + "nodes/<int:pk>/", views.NodeFormView.as_view(), name="annotation-node"),
    path(
        S + "nodes/<int:pk>/delete/",
        views.NodeDeleteView.as_view(),
        name="annotation-node-delete",
    ),
    path(
        S + "records/new/<str:collection>/",
        views.RecordFormView.as_view(),
        name="annotation-record-new",
    ),
    path(
        S + "records/<int:pk>/",
        views.RecordFormView.as_view(),
        name="annotation-record",
    ),
    path(
        S + "records/<int:pk>/delete/",
        views.RecordDeleteView.as_view(),
        name="annotation-record-delete",
    ),
    path(S + "terms/", views.TermLookupView.as_view(), name="annotation-terms"),
    path(
        S + "terms/select/",
        views.TermSelectView.as_view(),
        name="annotation-term-select",
    ),
    path(S + "terms/gap/", views.GapFlagView.as_view(), name="annotation-gap-flag"),
]

urlpatterns += [
    path(S + "check/", views.SetCheckView.as_view(), name="annotation-set-check"),
    path(S + "submit/", views.SubmitView.as_view(), name="annotation-submit"),
    path(S + "export/", views.ExportView.as_view(), name="annotation-export"),
    path(S + "graph/", views.GraphView.as_view(), name="annotation-graph"),
    path(
        S + "workbook/",
        views.WorkbookExportView.as_view(),
        name="annotation-workbook",
    ),
    path(
        S + "workbook/import/",
        views.WorkbookImportView.as_view(),
        name="annotation-workbook-import",
    ),
    path(
        S + "workbook/apply/",
        views.WorkbookApplyView.as_view(),
        name="annotation-workbook-apply",
    ),
    path(
        S + "review/statements/<int:pk>/",
        views.ReviewStatementView.as_view(),
        name="annotation-review-statement",
    ),
    path(
        S + "review/decision/",
        views.ReviewDecisionView.as_view(),
        name="annotation-review-decision",
    ),
]
