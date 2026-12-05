from django.urls import path

from . import views

urlpatterns = [
    path("projects/<int:pk>/gaps/", views.QueueView.as_view(), name="ecoskos-queue"),
    path(
        "projects/<int:pk>/gaps/merge/", views.MergeView.as_view(), name="ecoskos-merge"
    ),
    path(
        "projects/<int:pk>/requests/",
        views.RequestsView.as_view(),
        name="ecoskos-requests",
    ),
    path(
        "projects/<int:pk>/requests/export.<str:kind>",
        views.ExportView.as_view(),
        name="ecoskos-export",
    ),
    path(
        "projects/<int:pk>/replacements/",
        views.ReplacementsView.as_view(),
        name="ecoskos-replacements",
    ),
    path("clusters/<int:pk>/", views.ClusterView.as_view(), name="ecoskos-cluster"),
    path(
        "clusters/<int:pk>/terms/",
        views.ClusterTermsView.as_view(),
        name="ecoskos-cluster-terms",
    ),
    path(
        "clusters/<int:pk>/<str:action>/",
        views.ActionView.as_view(),
        name="ecoskos-action",
    ),
    path("actions/<int:pk>/revert/", views.RevertView.as_view(), name="ecoskos-revert"),
]
