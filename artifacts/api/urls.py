from django.urls import path

from artifacts.api.views import ArtifactContentView, ArtifactDownloadView

urlpatterns = [
    path(
        "artifacts/<int:artifact_id>/content/",
        ArtifactContentView.as_view(),
        name="artifact-content",
    ),
    path(
        "artifacts/<int:artifact_id>/download/",
        ArtifactDownloadView.as_view(),
        name="artifact-download",
    ),
]
