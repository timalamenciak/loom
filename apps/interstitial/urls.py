from django.urls import path, re_path

from . import views

API = r"^assignments/(?P<assignment_pk>\d+)/api/"
PAPER = API + r"documents/(?P<identifier>[0-9a-f]{32})"

urlpatterns = [
    path(
        "assignments/<int:assignment_pk>/",
        views.ReviewPageView.as_view(),
        name="interstitial-review",
    ),
    path(
        "assignments/<int:assignment_pk>/submit/",
        views.SubmitView.as_view(),
        name="interstitial-submit",
    ),
    path(
        "assignments/<int:assignment_pk>/restart/",
        views.RestartView.as_view(),
        name="interstitial-restart",
    ),
    path(
        "assignments/<int:assignment_pk>/reviewer/",
        views.ReviewerView.as_view(),
        name="interstitial-reviewer",
    ),
    path(
        "assignments/<int:assignment_pk>/reviewer/decision/",
        views.ReviewDecisionView.as_view(),
        name="interstitial-review-decision",
    ),
    # The page's JSON API: the stand-alone tool's routes, under one assignment.
    re_path(
        API + r"config$", views.ConfigApi.as_view(), name="interstitial-api-config"
    ),
    re_path(
        API + r"documents$",
        views.DocumentsApi.as_view(),
        name="interstitial-api-documents",
    ),
    re_path(
        PAPER + r"$", views.DocumentApi.as_view(), name="interstitial-api-document"
    ),
    re_path(
        PAPER + r"/coverage$",
        views.CoverageApi.as_view(),
        name="interstitial-api-coverage",
    ),
    re_path(
        PAPER + r"/download$",
        views.DownloadApi.as_view(),
        name="interstitial-api-download",
    ),
    re_path(
        PAPER
        + r"/findings/(?P<finding_id>[^/]+)/"
        + r"(?P<action>review|correct|split|reanchor|alignments|alignments/review|judgement/review)$",
        views.FindingApi.as_view(),
        name="interstitial-api-finding",
    ),
    re_path(
        PAPER + r"/source(?:/(?P<action>crossref|verify))?$",
        views.SourceApi.as_view(),
        name="interstitial-api-source",
    ),
    re_path(
        PAPER + r"/design/review$",
        views.DesignApi.as_view(),
        name="interstitial-api-design",
    ),
    re_path(
        PAPER + r"/terms$", views.TermsApi.as_view(), name="interstitial-api-terms"
    ),
    re_path(
        PAPER + r"/graph$", views.GraphApi.as_view(), name="interstitial-api-graph"
    ),
    re_path(
        PAPER + r"/graph/node/(?P<action>term|gap|synonym)$",
        views.GraphNodeActionApi.as_view(),
        name="interstitial-api-graph-node",
    ),
    re_path(
        PAPER + r"/findings/(?P<finding_id>[^/]+)/(?P<action>term|gap)$",
        views.FindingTermApi.as_view(),
        name="interstitial-api-finding-term",
    ),
    re_path(
        PAPER + r"/(?P<step>[a-z]+)$",
        views.StartApi.as_view(),
        name="interstitial-api-start",
    ),
]
