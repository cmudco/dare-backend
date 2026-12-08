"""HTTP endpoints for the memory feature."""

from drf_spectacular.utils import extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from memory.services import api_service as memory_service
from memory.services import (
    backfill,
    group_memory,
    omp_bundle,
    omp_export,
    omp_import,
    portability,
)

from .permissions import IsGroupMemoryEnabled
from .serializers import (
    ClearResponseSerializer,
    GroupDecideRequestSerializer,
    GroupDecisionSerializer,
    GroupProposalSerializer,
    GroupProposeRequestSerializer,
    GroupReviewSerializer,
    GroupSharedResponseSerializer,
    MemoryBackfillRequestSerializer,
    MemoryBackfillResponseSerializer,
    MemoryBackfillRunSerializer,
    MemoryImportRunSerializer,
    MemoryItemSerializer,
    MemorySearchRequestSerializer,
    MemorySearchResponseSerializer,
    OmpExportQuerySerializer,
    OmpReleaseResponseSerializer,
)

SERVICE_ERROR_STATUSES = {
    memory_service.MemoryNotFound: status.HTTP_404_NOT_FOUND,
    memory_service.MemoryInvalid: status.HTTP_400_BAD_REQUEST,
    memory_service.MemoryConflict: status.HTTP_409_CONFLICT,
    memory_service.MemoryUnavailable: status.HTTP_502_BAD_GATEWAY,
}


def _service_error_response(error):
    response_status = SERVICE_ERROR_STATUSES.get(
        type(error), status.HTTP_500_INTERNAL_SERVER_ERROR
    )
    if not str(error) and not error.payload:
        return Response(status=response_status)
    return Response(
        {"detail": str(error), **error.payload},
        status=response_status,
    )


class MemoryViewSet(viewsets.ViewSet):
    """Expose the authenticated user's memory store."""

    permission_classes = [IsAuthenticated]

    def list(self, request):
        items = memory_service.list_items(
            request.user,
            retired=request.query_params.get("state") == "retired",
        )
        return Response(MemoryItemSerializer(items, many=True).data)

    def retrieve(self, request, pk=None):
        try:
            item = memory_service.get_item(request.user, pk)
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(MemoryItemSerializer(item).data)

    def partial_update(self, request, pk=None):
        content = request.data.get("content")
        if content is None:
            return Response(
                {"detail": "A content field is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            item = memory_service.update_item(request.user, pk, str(content))
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        if item is None:
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response(MemoryItemSerializer(item).data)

    def destroy(self, request, pk=None):
        try:
            memory_service.forget_item(request.user, pk)
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"])
    def search(self, request):
        serializer = MemorySearchRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payload = memory_service.search_items(
            request.user,
            serializer.validated_data["query"].strip(),
        )
        return Response(MemorySearchResponseSerializer(payload).data)

    @action(detail=False, methods=["delete"])
    def clear(self, request):
        try:
            payload = memory_service.clear_store(request.user)
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(ClearResponseSerializer(payload).data)

    def document(self, request):
        try:
            if request.method.lower() == "get":
                payload = memory_service.get_document(request.user)
            else:
                payload = memory_service.save_document(
                    request.user, request.data.get("markdown")
                )
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(payload)

    def consolidate(self, request):
        try:
            if request.method.lower() == "get":
                payload = memory_service.get_consolidation(request.user)
            else:
                payload = memory_service.apply_consolidation(
                    request.user, request.data or {}
                )
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(payload)

    def ledger(self, request):
        return Response(
            memory_service.get_ledger(
                request.user,
                request.query_params.get("limit", 100),
            )
        )

    def hold(self, request):
        try:
            item = memory_service.set_hold(
                request.user,
                request.data.get("id"),
                request.data.get("held"),
            )
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(MemoryItemSerializer(item).data)

    def sessions(self, request):
        query = (request.query_params.get("q") or "").strip()[:2000]
        since = (request.query_params.get("since") or "").strip() or None
        until = (request.query_params.get("until") or "").strip() or None
        try:
            payload = memory_service.get_sessions(
                request.user,
                query=query,
                since=since,
                until=until,
            )
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(payload)

    def export(self, request):
        return Response(portability.export_bundle(request.user))

    @extend_schema(
        summary="Export memory as an Open Memory Protocol archive",
        parameters=[OmpExportQuerySerializer],
    )
    def omp_export(self, request):
        query = OmpExportQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return Response(
            omp_export.export_archive(
                request.user,
                include_sensitive=query.validated_data["include_sensitive"],
            )
        )

    @extend_schema(summary="One memory as its Open Memory Protocol record")
    def omp_record(self, request, record_id):
        payload = omp_export.export_record(request.user, str(record_id))
        if payload is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(payload)

    @extend_schema(
        summary="Import an Open Memory Protocol archive",
        responses={201: MemoryImportRunSerializer},
    )
    def omp_import(self, request):
        bundle = request.FILES.get("file")
        try:
            run = (
                omp_bundle.import_bundle(request.user, bundle)
                if bundle
                else omp_import.import_archive(request.user, request.data)
            )
        except omp_import.OmpImportError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            MemoryImportRunSerializer(run).data, status=status.HTTP_201_CREATED
        )

    @extend_schema(
        summary="Release every imported memory that is still held",
        request=None,
        responses={200: OmpReleaseResponseSerializer},
    )
    def omp_release(self, request):
        payload = omp_import.release_imports(request.user)
        return Response(OmpReleaseResponseSerializer(payload).data)

    def import_bundle(self, request):
        try:
            payload = portability.import_bundle(request.user, request.data)
        except portability.ImportError_ as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(payload, status=status.HTTP_201_CREATED)

    def import_foreign(self, request):
        try:
            payload = portability.import_foreign(request.user, request.data.get("text"))
        except portability.ImportError_ as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(payload, status=status.HTTP_202_ACCEPTED)

    def recall(self, request):
        query = (request.query_params.get("q") or "").strip()[:2000]
        try:
            payload = memory_service.get_recall(request.user, query)
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(payload)

    @extend_schema(
        methods=["GET"],
        summary="Get historical memory build progress",
        responses={200: MemoryBackfillResponseSerializer},
    )
    @extend_schema(
        methods=["POST"],
        summary="Build memory from historical conversations",
        request=MemoryBackfillRequestSerializer,
        responses={
            200: MemoryBackfillResponseSerializer,
            202: MemoryBackfillResponseSerializer,
        },
    )
    @extend_schema(
        methods=["DELETE"],
        summary="Stop an active historical memory build",
        responses={200: MemoryBackfillResponseSerializer},
    )
    def backfill(self, request):
        if request.method.lower() == "get":
            run = backfill.latest_run(request.user)
            return Response(
                {
                    "run": (
                        MemoryBackfillRunSerializer(run).data
                        if run is not None
                        else None
                    )
                }
            )

        if request.method.lower() == "delete":
            run = backfill.stop_run(request.user)
            return Response(
                {
                    "run": (
                        MemoryBackfillRunSerializer(run).data
                        if run is not None
                        else None
                    )
                }
            )

        input_serializer = MemoryBackfillRequestSerializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)

        try:
            run, created = backfill.start_run(
                request.user,
                since=input_serializer.validated_data.get("since"),
                until=input_serializer.validated_data.get("until"),
            )
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(
            {"run": MemoryBackfillRunSerializer(run).data},
            status=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK,
        )


class GroupMemoryViewSet(viewsets.ViewSet):
    """Memories a person shares with their group once its owner approves."""

    permission_classes = [IsAuthenticated, IsGroupMemoryEnabled]

    @extend_schema(
        summary="Memories the caller's group shares with them",
        responses={200: GroupSharedResponseSerializer},
    )
    def shared(self, request):
        payload = group_memory.shared_for_member(request.user)
        return Response(GroupSharedResponseSerializer(payload).data)

    @extend_schema(summary="Remove a shared group memory", responses={204: None})
    def remove_shared(self, request, memory_id):
        try:
            group_memory.remove_shared(request.user, memory_id)
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        methods=["GET"],
        summary="The caller's own group memory proposals",
        responses={200: GroupProposalSerializer(many=True)},
    )
    @extend_schema(
        methods=["POST"],
        summary="Propose one of the caller's memories to their group",
        request=GroupProposeRequestSerializer,
        responses={201: GroupProposalSerializer},
    )
    def proposals(self, request):
        if request.method.lower() == "get":
            proposals = group_memory.my_proposals(request.user)
            return Response(GroupProposalSerializer(proposals, many=True).data)

        serializer = GroupProposeRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            proposal = group_memory.propose(
                request.user, serializer.validated_data["record_id"]
            )
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(
            GroupProposalSerializer(proposal).data, status=status.HTTP_201_CREATED
        )

    @extend_schema(
        summary="Withdraw an undecided proposal",
        request=None,
        responses={200: GroupProposalSerializer},
    )
    def withdraw(self, request, proposal_id):
        try:
            proposal = group_memory.withdraw(request.user, proposal_id)
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(GroupProposalSerializer(proposal).data)

    @extend_schema(
        summary="Proposals and shared memories of each group the caller owns",
        responses={200: GroupReviewSerializer(many=True)},
    )
    def review(self, request):
        reviews = group_memory.review(request.user)
        return Response(GroupReviewSerializer(reviews, many=True).data)

    @extend_schema(
        summary="Approve or decline a proposal as the group's owner",
        request=GroupDecideRequestSerializer,
        responses={200: GroupDecisionSerializer},
    )
    def decide(self, request, proposal_id):
        serializer = GroupDecideRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            proposal = group_memory.decide(
                request.user,
                proposal_id,
                serializer.validated_data["decision"],
                serializer.validated_data["reason"],
            )
        except memory_service.MemoryServiceError as error:
            return _service_error_response(error)
        return Response(GroupDecisionSerializer(proposal).data)
