"""Memory API URL configuration.

The compat surface (items / search / clear) keeps the round-1 frontend
working unchanged; the v2 surface exposes the layered store for round 2.
"""

from django.urls import include, path
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.renderers import JSONRenderer
from rest_framework.routers import DefaultRouter

from memory.api.views import GroupMemoryViewSet, MemoryViewSet

router = DefaultRouter()
router.register(r"items", MemoryViewSet, basename="memory")

urlpatterns = [
    path("", include(router.urls)),
    # Explicit paths for custom actions that need simpler URLs
    path("search/", MemoryViewSet.as_view({"post": "search"}), name="memory-search"),
    path("clear/", MemoryViewSet.as_view({"delete": "clear"}), name="memory-clear"),
    # v2 — the layered surface
    path(
        "v2/document/",
        MemoryViewSet.as_view({"get": "document", "put": "document"}),
        name="memory-v2-document",
    ),
    path(
        "v2/ledger/",
        MemoryViewSet.as_view({"get": "ledger"}),
        name="memory-v2-ledger",
    ),
    path(
        "v2/hold/",
        MemoryViewSet.as_view({"post": "hold"}),
        name="memory-v2-hold",
    ),
    path(
        "v2/consolidate/",
        MemoryViewSet.as_view({"get": "consolidate", "post": "consolidate"}),
        name="memory-v2-consolidate",
    ),
    path(
        "v2/recall/",
        MemoryViewSet.as_view({"get": "recall"}),
        name="memory-v2-recall",
    ),
    path(
        "v2/export/",
        MemoryViewSet.as_view({"get": "export"}),
        name="memory-v2-export",
    ),
    path(
        "v2/omp/export/",
        # OMP field names are snake_case on the wire, so this route skips the
        # global camel-case renderer.
        MemoryViewSet.as_view({"get": "omp_export"}, renderer_classes=[JSONRenderer]),
        name="memory-v2-omp-export",
    ),
    path(
        "v2/omp/records/<uuid:record_id>/",
        MemoryViewSet.as_view({"get": "omp_record"}, renderer_classes=[JSONRenderer]),
        name="memory-v2-omp-record",
    ),
    path(
        "v2/omp/import/",
        # The file's own field names must arrive untouched, so this route
        # skips the global camel-case parser. A bundle arrives as an upload.
        MemoryViewSet.as_view(
            {"post": "omp_import"}, parser_classes=[JSONParser, MultiPartParser]
        ),
        name="memory-v2-omp-import",
    ),
    path(
        "v2/omp/imports/release/",
        MemoryViewSet.as_view({"post": "omp_release"}),
        name="memory-v2-omp-release",
    ),
    path(
        "v2/import/",
        MemoryViewSet.as_view({"post": "import_bundle"}),
        name="memory-v2-import",
    ),
    path(
        "v2/import/foreign/",
        MemoryViewSet.as_view({"post": "import_foreign"}),
        name="memory-v2-import-foreign",
    ),
    path(
        "v2/sessions/",
        MemoryViewSet.as_view({"get": "sessions"}),
        name="memory-v2-sessions",
    ),
    path(
        "v2/backfill/",
        MemoryViewSet.as_view(
            {"get": "backfill", "post": "backfill", "delete": "backfill"}
        ),
        name="memory-v2-backfill",
    ),
    path(
        "v2/group/shared/",
        GroupMemoryViewSet.as_view({"get": "shared"}),
        name="memory-v2-group-shared",
    ),
    path(
        "v2/group/shared/<int:memory_id>/",
        GroupMemoryViewSet.as_view({"delete": "remove_shared"}),
        name="memory-v2-group-shared-detail",
    ),
    path(
        "v2/group/proposals/",
        GroupMemoryViewSet.as_view({"get": "proposals", "post": "proposals"}),
        name="memory-v2-group-proposals",
    ),
    path(
        "v2/group/proposals/<int:proposal_id>/withdraw/",
        GroupMemoryViewSet.as_view({"post": "withdraw"}),
        name="memory-v2-group-proposal-withdraw",
    ),
    path(
        "v2/group/review/",
        GroupMemoryViewSet.as_view({"get": "review"}),
        name="memory-v2-group-review",
    ),
    path(
        "v2/group/review/<int:proposal_id>/decide/",
        GroupMemoryViewSet.as_view({"post": "decide"}),
        name="memory-v2-group-decide",
    ),
]
