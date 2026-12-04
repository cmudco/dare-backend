from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.http import HttpResponse
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)
from conversations.api.views import ArtifactDownloadView

def empty_view(request):
    return HttpResponse('')

admin_paths = [
    path("admin/", admin.site.urls),
]

app_paths = [
    path("api/artifacts/<int:artifact_id>/download/", ArtifactDownloadView.as_view(), name="artifact-download"),
    path('django-rq/', include('django_rq.urls')),
    path("", include("common.urls")),
    path("users/", include("users.urls"), name="users"),
    path("account/oidc/", include("users.oidc_urls")),
    path("account/", include("allauth.account.urls")),
    path("", include("files.urls", namespace="files")),
    path("", include("conversations.urls", namespace="conversations")),
    path("", include("prompts.urls", namespace="prompts")),
    path("", include("agents.urls", namespace="agents")),
    path("", include("workflows.urls", namespace="workflows")),
    path("", include("billing.urls", namespace="billing")),
    path("", include("notifications.urls", namespace="notifications")),
    path("", include("api_keys.urls")),
    path("mcp/", include("mcp.urls", namespace="mcp")),
    path("dare/", include("dare_tools.urls", namespace="dare_tools")),
    path("", include("memory.urls", namespace="memory")),
    path("", include("data_exports.urls", namespace="data_exports")),
    path("", include("sharing.urls", namespace="sharing")),
    path("", include("feature_flags.urls", namespace="feature_flags")),
    path("", include("research.urls", namespace="research")),
    path("", include("libraries.urls", namespace="libraries")),
    path("", include("projects.urls", namespace="projects")),
    path("", include("knowledge_graph.urls", namespace="knowledge_graph")),
    path("", include("assistant.urls", namespace="assistant")),
    path("", include("release_notes.urls", namespace="release_notes")),
    path("", include("assessments.urls", namespace="assessments")),
    path("", include("core.urls", namespace="core")),
]

if settings.SYFTBOX_INSTALLED:
    app_paths.append(
        path("syftbox/", include("syftbox.urls", namespace="syftbox"))
    )

api_docs_paths = [
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
]

other_paths = [
    path('password-reset/<str:uidb64>/<str:token>/', empty_view, name='password_reset_confirm'),
]

urlpatterns = admin_paths + app_paths + api_docs_paths + other_paths

# DEBUG-only. Static files are served by WhiteNoise; media needs a reverse proxy.
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
# TODO: Yet to be implemented
# handler404 = Error404View.as_view()
# handler500 = Error500View.as_view()
# handler403 = Error403View.as_view()
# handler400 = Error400View.as_view()

admin.site.site_title = "DARE Administration"
admin.site.site_header = "DARE Administration"
admin.site.index_title = "DARE Administration"
