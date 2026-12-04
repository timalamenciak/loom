from django.urls import path

from apps.annotation.views import ManualWorkflowPlaceholderView

urlpatterns = [
    path(
        "<int:pk>/documents/<int:doc_pk>/annotate/",
        ManualWorkflowPlaceholderView.as_view(),
        name="annotate",
    ),
    path(
        "<int:pk>/documents/<int:doc_pk>/review/",
        ManualWorkflowPlaceholderView.as_view(reviewing=True),
        name="review-document",
    ),
]
