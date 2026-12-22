import json
import logging
import mimetypes
import os
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import BooleanField, Count, Exists, OuterRef, Prefetch, Q, Value
from django.db.models.functions import Lower
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django_rq import get_queue
from djangorestframework_camel_case.parser import CamelCaseJSONParser
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from billing.services import WalletService
from common.permissions import IsOwner
from conversations.models import Conversation
from core.models import DareConfig
from core.services.document_crop_service import (
    CROP_CONTENT_TYPE,
    DocumentCropService,
    ElementNotFound,
)
from core.services.document_processor import DocumentProcessor
from core.services.file_processor import FileProcessor
from core.services.file_upload_service import FileUploadService
from core.services.index_health import check_index_health
from core.services.token_counting import measure_file_per_provider
from core.services.vision_model_service import (
    VisionModelNotOffered,
    list_vision_models,
    resolve_vision_model,
    select_vision_model,
)
from core.storage.constants import StorageBackendChoice
from feature_flags.permissions import IsOcrEnabled, IsRagEnabled

from ..constants import FileStatus
from ..models import DocumentChunk, File, FileShare, Folder, Tag
from ..services.document_map_service import DocumentMapService
from ..services.document_ocr_approval_service import (
    DocumentOcrApprovalCommand,
    DocumentOcrApprovalService,
    DocumentOcrInvalidState,
    DocumentOcrModelError,
    DocumentOcrNotFound,
    DocumentOcrPageLimitError,
    DocumentOcrQueueError,
)
from ..services.document_reprocessing_service import (
    DocumentReprocessingCommand,
    DocumentReprocessingService,
    ReprocessingQueueError,
    ReprocessingUnavailable,
)
from ..services.file_copy_service import copy_file_to_user, read_file_bytes
from ..services.library_service import (
    LibraryItemNotFound,
    add_tags_to_files,
    remove_tags_from_files,
    search_file_contents,
)
from ..services.trash_service import (
    deleted_files,
    move_to_trash,
    purge_files,
    restore_files,
)
from .serializers import (
    BulkTagSerializer,
    ContentMatchSerializer,
    ContentSearchQuerySerializer,
    DeletedFileSerializer,
    DocumentOcrApprovalSerializer,
    FileIdsSerializer,
    FileProcessingJourneySerializer,
    FileReprocessingSerializer,
    FileSerializer,
    FileShareSerializer,
    FileStructureSerializer,
    FileTagsSerializer,
    FileUploadOptionsSerializer,
    FolderSerializer,
    TagSerializer,
    VisionModelCandidateSerializer,
    VisionModelSelectionSerializer,
)

# Only reached for SyftBox-backed files, which cannot exist without the package.
if settings.SYFTBOX_INSTALLED:
    from core.storage.backends import SyftBoxStorage
    from core.storage.permission_service import SyftBoxPermissionService
    from syftbox.services.syftbox_file_service import SyftBoxFileService
    from syftbox.services.syftbox_permission_service import (
        SyftBoxPermissionService as SyftBoxApiPermissionService,
    )

logger = logging.getLogger(__name__)
User = get_user_model()

# Statuses whose stored bytes are complete, so the original can be served.
# Embedding success is a separate question from whether the file is readable.
VIEWABLE_FILE_STATUSES = (FileStatus.PROCESSED, FileStatus.NEEDS_OCR)


class FileViewSet(viewsets.ModelViewSet):
    serializer_class = FileSerializer
    permission_classes = [IsAuthenticated, IsOwner]
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    # Actions that start document processing. Reading, serving and deleting
    # stay open so existing files (chat images included) remain reachable.
    PROCESSING_ACTIONS = ("create", "reprocess", "import_file", "approve_ocr")

    def get_permissions(self):
        permissions = super().get_permissions()
        if self.action in self.PROCESSING_ACTIONS:
            permissions.append(IsRagEnabled())
        if self.action == "approve_ocr":
            permissions.append(IsOcrEnabled())
        return permissions

    def get_queryset(self):
        return (
            File.active_objects.filter(user=self.request.user)
            .select_related("ocr_request")
            .prefetch_related("tags")
            .annotate(
                is_shared_by_me=Exists(FileShare.objects.filter(file=OuterRef("pk"))),
                is_shared_publicly=Exists(
                    FileShare.objects.filter(file=OuterRef("pk"), shared_with=None)
                ),
            )
            .order_by(Lower("name"))
        )

    def create(self, request):
        uploaded_files = request.FILES.getlist("files")
        file_names = request.data.getlist("names")

        if not uploaded_files:
            return Response(
                {"error": "No files uploaded."}, status=status.HTTP_400_BAD_REQUEST
            )

        options = FileUploadOptionsSerializer(data=request.data)
        options.is_valid(raise_exception=True)
        folder_id = options.validated_data.get("folder_id")
        folder = (
            get_object_or_404(Folder, pk=folder_id, user=request.user)
            if folder_id is not None
            else None
        )
        tags_data = request.data.get("tags", "[]")
        tag_ids = FileUploadService.parse_tags(tags_data)
        chunk_size = request.data.get("chunk_size")
        overlap_size = request.data.get("overlap_size")

        try:
            file_instances = FileUploadService.upload_files(
                uploaded_files,
                file_names,
                request.user,
                tag_ids,
                chunk_size=chunk_size,
                overlap_size=overlap_size,
                processing_mode=options.validated_data["processing_mode"],
                folder=folder,
            )
            serializer = self.get_serializer(file_instances, many=True)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response(
                {"error": f"Error uploading files: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(
        detail=True,
        methods=["post"],
        url_path="approve-ocr",
        parser_classes=[CamelCaseJSONParser],
    )
    def approve_ocr(self, request, pk=None):
        payload = DocumentOcrApprovalSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        command = DocumentOcrApprovalCommand(
            file_id=int(pk),
            user_id=request.user.id,
            page_limit=payload.validated_data["page_limit"],
            model_identifier=payload.validated_data["model_identifier"],
        )
        try:
            file = DocumentOcrApprovalService().start(command)
        except DocumentOcrNotFound:
            return Response(status=status.HTTP_404_NOT_FOUND)
        except DocumentOcrInvalidState as error:
            return Response({"error": str(error)}, status=status.HTTP_409_CONFLICT)
        except (DocumentOcrPageLimitError, DocumentOcrModelError) as error:
            return Response({"error": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        except DocumentOcrQueueError as error:
            return Response(
                {"error": str(error)},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(self.get_serializer(file).data, status=status.HTTP_202_ACCEPTED)

    @action(
        detail=False,
        methods=["get", "patch"],
        url_path="vision-models",
        parser_classes=[CamelCaseJSONParser],
    )
    def vision_models(self, request):
        """Vision-capable models in the active wallet, and the user's default.

        PATCH stores the default used for automatic scanned-page transcription
        and figure description; an empty identifier restores the recommendation.
        """
        if request.method == "PATCH":
            payload = VisionModelSelectionSerializer(data=request.data)
            payload.is_valid(raise_exception=True)
            identifier = payload.validated_data["model_identifier"]
            if identifier:
                try:
                    select_vision_model(request.user, identifier)
                except VisionModelNotOffered as error:
                    return Response(
                        {"error": str(error)}, status=status.HTTP_400_BAD_REQUEST
                    )
            request.user.vision_model = identifier
            request.user.save(update_fields=["vision_model"])

        candidates = list_vision_models(request.user)
        selected = resolve_vision_model(request.user, request.user.vision_model)
        return Response(
            {
                "models": VisionModelCandidateSerializer(candidates, many=True).data,
                "selected": selected.model.identifier if selected else "",
            }
        )

    @action(
        detail=False,
        methods=["post"],
        url_path="job-statuses",
        parser_classes=[JSONParser],
    )
    def get_job_statuses(self, request):
        try:
            file_ids = request.data.get("fileIds", [])
            if not file_ids:
                return Response(
                    {"error": "No file IDs provided"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            files = File.active_objects.filter(id__in=file_ids, user=request.user)
            queue = get_queue()

            response_data = []
            for file in files:
                job = queue.fetch_job(file.job_id) if file.job_id else None
                status_data = {
                    "fileId": file.id,
                    "jobId": file.job_id,
                    "status": file.get_status_display(),
                    "statusCode": file.status,
                    "processingStage": file.processing_stage,
                    "parserName": file.parser_name,
                }
                if job:
                    status_data["jobStatus"] = job.get_status()
                    if job.is_failed:
                        error_message = (
                            str(job.exc_info) if job.exc_info else "Unknown error"
                        )
                        status_data["error"] = error_message
                        logger.error(
                            f"Job failed for file ID {file.id}: {error_message}"
                        )

                if file.status == FileStatus.FAILED:
                    status_data["error"] = "File processing failed"
                    if file.error_message:
                        status_data["errorDetails"] = file.error_message
                    else:
                        logger.error(
                            f"File with ID {file.id} has failed status but no error message"
                        )

                response_data.append(status_data)

            return Response(response_data, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"Error in get_job_statuses: {str(e)}")
            return Response(
                {"error": "Internal server error"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(detail=True, methods=["get"], url_path="tokens")
    def tokens(self, request, pk=None):
        """Tokens of this file on each provider, by that provider's tokenizer."""
        file = self.get_object()
        # Its text is being rewritten; a count now would outlive the new text.
        if file.status == FileStatus.PROCESSING:
            return Response(
                {"detail": "This file is still processing."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(
            [
                {
                    "provider": llm.provider,
                    "model": llm.name,
                    "tokens": size.estimated_tokens,
                    "estimated": size.estimated,
                }
                for llm, size in measure_file_per_provider(file.pk)
            ]
        )

    @action(detail=False, methods=["post"], url_path="move")
    def move_files_to_folder(self, request):
        file_ids = request.data.get("fileIds", [])
        folder_id = request.data.get("folderId")

        if not file_ids:
            return Response(
                {"error": "No file IDs provided."}, status=status.HTTP_400_BAD_REQUEST
            )

        files = File.active_objects.filter(id__in=file_ids, user=request.user)

        if folder_id:
            try:
                folder = Folder.objects.get(id=folder_id, user=request.user)
                folder.files.add(*files)
                return Response(
                    {"status": "Files moved to folder successfully"},
                    status=status.HTTP_200_OK,
                )
            except Folder.DoesNotExist:
                return Response(
                    {"error": "Folder not found."}, status=status.HTTP_404_NOT_FOUND
                )
        else:
            for file in files:
                file.folders.clear()
            return Response(
                {"status": "Files removed from all folders"}, status=status.HTTP_200_OK
            )

    @action(detail=False, methods=["get"], url_path="by-owner/(?P<owner_id>[^/.]+)")
    def get_files_by_owner(self, request, owner_id=None):
        """
        Get files owned by a specific user (for forked conversations).

        Returns files that are associated with published conversations.
        This ensures users can only access files from shared conversations.
        """
        try:
            owner_id = int(owner_id)
        except (ValueError, TypeError):
            return Response(
                {"error": "Invalid owner ID"}, status=status.HTTP_400_BAD_REQUEST
            )

        all_file_ids = set()

        # Get files from published conversations
        published_conversations = Conversation.active_objects.filter(
            user_id=owner_id, is_published=True
        ).values_list("selected_file_ids", "selected_embedding_ids")

        for selected_file_ids, selected_embedding_ids in published_conversations:
            if selected_file_ids:
                all_file_ids.update(selected_file_ids)
            if selected_embedding_ids:
                all_file_ids.update(selected_embedding_ids)

        if not all_file_ids:
            return Response({"results": []}, status=status.HTTP_200_OK)

        files = (
            File.active_objects.filter(id__in=all_file_ids, user_id=owner_id)
            .annotate(
                is_shared_by_me=Exists(FileShare.objects.filter(file=OuterRef("pk"))),
                is_shared_publicly=Exists(
                    FileShare.objects.filter(file=OuterRef("pk"), shared_with=None)
                ),
            )
            .order_by(Lower("name"))
        )

        serializer = self.get_serializer(files, many=True)
        return Response({"results": serializer.data}, status=status.HTTP_200_OK)

    @action(
        detail=False,
        methods=["post"],
        url_path="bulk-delete",
        parser_classes=[JSONParser],
    )
    def bulk_delete(self, request):
        """
        Permanently delete many files (Socratic Bots relies on this).
        DARE moves files to Recently deleted with ``trash`` instead.
        Expected payload: {"fileIds": [1, 2, 3, ...]}
        """
        file_ids = request.data.get("fileIds", [])

        if not file_ids:
            return Response(
                {"error": "No file IDs provided."}, status=status.HTTP_400_BAD_REQUEST
            )

        if not isinstance(file_ids, list):
            return Response(
                {"error": "fileIds must be a list."}, status=status.HTTP_400_BAD_REQUEST
            )

        files = File.active_objects.filter(id__in=file_ids, user=request.user)

        if not files.exists():
            return Response(
                {"error": "No valid files found to delete."},
                status=status.HTTP_404_NOT_FOUND,
            )

        deleted_files = []
        failed_files = []

        for file in files:
            try:
                file_data = {"id": file.id, "name": file.name}
                self.perform_destroy(file)
                deleted_files.append(file_data)
            except Exception as e:
                logger.error(f"Error deleting file ID {file.id}: {str(e)}")
                failed_files.append({"id": file.id, "error": str(e)})

        response_data = {
            "status": "Bulk delete completed",
            "deleted_count": len(deleted_files),
            "failed_count": len(failed_files),
            "requested_count": len(file_ids),
        }

        if failed_files:
            response_data["failed_files"] = failed_files

        return Response(response_data, status=status.HTTP_200_OK)

    @action(
        detail=False,
        methods=["post"],
        url_path="trash",
        parser_classes=[CamelCaseJSONParser],
    )
    def trash(self, request):
        """Move files to Recently deleted: {"fileIds": [...]}."""
        body = FileIdsSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        moved = move_to_trash(request.user, body.validated_data["file_ids"])
        return Response({"deleted": moved})

    @action(detail=False, methods=["get"], url_path="deleted")
    def deleted(self, request):
        """The user's soft-deleted files, most recently deleted first."""
        page = self.paginate_queryset(deleted_files(request.user))
        return self.get_paginated_response(DeletedFileSerializer(page, many=True).data)

    @action(
        detail=False,
        methods=["post"],
        url_path="restore",
        parser_classes=[CamelCaseJSONParser],
    )
    def restore(self, request):
        """Bring soft-deleted files back: {"fileIds": [...]}."""
        body = FileIdsSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        restored = restore_files(request.user, body.validated_data["file_ids"])
        return Response({"restored": restored})

    @action(
        detail=False,
        methods=["post"],
        url_path="purge",
        parser_classes=[CamelCaseJSONParser],
    )
    def purge(self, request):
        """Permanently delete soft-deleted files: {"fileIds": [...]}."""
        body = FileIdsSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        deleted = purge_files(request.user, body.validated_data["file_ids"])
        return Response({"deleted": deleted})

    @action(
        detail=False,
        methods=["post"],
        url_path="bulk-tags",
        parser_classes=[CamelCaseJSONParser],
    )
    def bulk_tags(self, request):
        """Add tags to many files at once: {"fileIds": [...], "tagIds": [...]}."""
        serializer = BulkTagSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            files = add_tags_to_files(request.user, **serializer.validated_data)
        except LibraryItemNotFound:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response({"files": FileTagsSerializer(files, many=True).data})

    @action(
        detail=False,
        methods=["post"],
        url_path="bulk-untag",
        parser_classes=[CamelCaseJSONParser],
    )
    def bulk_untag(self, request):
        """Remove tags from many files at once: {"fileIds": [...], "tagIds": [...]}."""
        serializer = BulkTagSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            files = remove_tags_from_files(request.user, **serializer.validated_data)
        except LibraryItemNotFound:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response({"files": FileTagsSerializer(files, many=True).data})

    @action(detail=False, methods=["get"], url_path="content-search")
    def content_search(self, request):
        """Files whose text contains `q`, with the first matching passage."""
        serializer = ContentSearchQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        matches = search_file_contents(request.user, serializer.validated_data["q"])
        return Response({"results": ContentMatchSerializer(matches, many=True).data})

    # -------------------------------------------------------------------------
    # SyftBox File Sharing Actions
    # -------------------------------------------------------------------------

    def _get_syftbox_file_path(self, file_obj):
        """Return the SyftBox filesystem path for a file."""
        # SyftBoxClientWrapper usage intentionally disabled.
        return file_obj.file.path

    def _set_syftbox_read_permissions(self, owner_user, file_obj, readers):
        """Apply SyftBox read ACL for a file using the provided reader emails."""
        storage = SyftBoxStorage(user_email=owner_user.email)
        token, acl_path, pattern = storage.build_permission_context(file_obj.name)
        SyftBoxApiPermissionService(owner_email=owner_user.email).set_read_permissions(
            access_token=token,
            acl_path=acl_path,
            pattern=pattern,
            readers=readers,
        )

    def _get_import_access_token(self, request, is_publicly_shared):
        """Resolve SyftBox token for import reads."""
        # Through the package's resolver so credentials come from
        # SyftBoxAccount, falling back to the legacy columns on these models
        # for any identity not yet backfilled.
        from syftbox_connect.credentials import access_token_for

        if is_publicly_shared:
            return access_token_for(DareConfig.active_objects.first().project_email)
        return access_token_for(request.user.email)

    @action(
        detail=True,
        methods=["post", "delete"],
        url_path="share",
        parser_classes=[JSONParser],
    )
    def share(self, request, pk=None):
        """
        POST  – Share a SyftBox file with a specific user by email.
                Payload: {"email": "alex.chen@example.com"}
                Response: {"detail": "File shared successfully."}

        DELETE – Remove a specific user's access by email.
                 Payload: {"email": "alex.chen@example.com"}
                 Response: {"detail": "Access removed successfully."}
        """
        if request.method == "POST":
            return self._share_with_user(request, pk)
        return self._unshare_from_user(request, pk)

    def _share_with_user(self, request, pk):
        file_obj = self.get_object()

        if file_obj.storage_backend != StorageBackendChoice.SYFTBOX:
            return Response(
                {"error": "Only SyftBox files can be shared."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        email = request.data.get("email")
        if not email:
            return Response(
                {"error": "'email' field is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            shared_with_user = User.objects.get(email=email)
        except User.DoesNotExist:
            return Response(
                {"error": "No user found with that email."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if shared_with_user == request.user:
            return Response(
                {"error": "You cannot share a file with yourself."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        _, created = FileShare.objects.get_or_create(
            file=file_obj,
            shared_with=shared_with_user,
            defaults={"shared_by": request.user},
        )
        if not created:
            return Response(
                {"error": "File is already shared with this user."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            all_shared_emails = list(
                FileShare.objects.filter(file=file_obj, shared_with__isnull=False)
                .values_list("shared_with__email", flat=True)
                .distinct()
            )
            self._set_syftbox_read_permissions(
                owner_user=request.user, file_obj=file_obj, readers=all_shared_emails
            )
        except Exception as e:
            logger.error(
                f"SyftBox permission update failed for file {file_obj.id}: {e}"
            )

        return Response(
            {"detail": "File shared successfully."}, status=status.HTTP_201_CREATED
        )

    def _unshare_from_user(self, request, pk):
        file_obj = self.get_object()

        email = request.data.get("email")
        if not email:
            return Response(
                {"error": "'email' field is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            shared_with_user = User.objects.get(email=email)
        except User.DoesNotExist:
            return Response(
                {"error": "No user found with that email."},
                status=status.HTTP_404_NOT_FOUND,
            )

        deleted, _ = FileShare.objects.filter(
            file=file_obj, shared_with=shared_with_user
        ).delete()

        if not deleted:
            return Response(
                {"error": "Share record not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            remaining_shared_emails = list(
                FileShare.objects.filter(file=file_obj, shared_with__isnull=False)
                .values_list("shared_with__email", flat=True)
                .distinct()
            )
            self._set_syftbox_read_permissions(
                owner_user=request.user,
                file_obj=file_obj,
                readers=remaining_shared_emails,
            )
        except Exception as e:
            logger.error(
                f"SyftBox permission revoke failed for file {file_obj.id}: {e}"
            )

        return Response(
            {"detail": "Access removed successfully."}, status=status.HTTP_200_OK
        )

    @action(
        detail=True,
        methods=["patch"],
        url_path="share-public",
        parser_classes=[JSONParser],
    )
    def share_public(self, request, pk=None):
        """
        Toggle public (everyone) sharing on or off for a SyftBox file.

        Payload:  {"share_with_everyone": true|false}
        Response: Full updated file object with is_shared_by_me and is_shared_publicly.
        """
        file_obj = self.get_object()

        if file_obj.storage_backend != StorageBackendChoice.SYFTBOX:
            return Response(
                {"error": "Only SyftBox files can be shared publicly."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Accept both snake_case and camelCase from the client
        share_with_everyone = request.data.get(
            "share_with_everyone", request.data.get("shareWithEveryone")
        )
        if share_with_everyone is None:
            return Response(
                {"error": "'share_with_everyone' field is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        permission_service = SyftBoxPermissionService()

        if share_with_everyone:
            _, created = FileShare.objects.get_or_create(
                file=file_obj,
                shared_with=None,
                defaults={"shared_by": request.user},
            )
            if created:
                try:
                    config = DareConfig.active_objects.first()
                    self._set_syftbox_read_permissions(
                        owner_user=request.user,
                        file_obj=file_obj,
                        readers=[config.project_email],
                    )
                except Exception as e:
                    logger.error(
                        f"SyftBox everyone-grant failed for file {file_obj.id}: {e}"
                    )
        else:
            deleted, _ = FileShare.objects.filter(
                file=file_obj, shared_with=None
            ).delete()
            if deleted:
                try:
                    permission_service.revoke_everyone_read_access(
                        self._get_syftbox_file_path(file_obj)
                    )
                except Exception as e:
                    logger.error(
                        f"SyftBox everyone-revoke failed for file {file_obj.id}: {e}"
                    )

        # Return refreshed file object with updated annotations
        refreshed = (
            File.active_objects.filter(pk=file_obj.pk)
            .annotate(
                is_shared_by_me=Exists(FileShare.objects.filter(file=OuterRef("pk"))),
                is_shared_publicly=Exists(
                    FileShare.objects.filter(file=OuterRef("pk"), shared_with=None)
                ),
            )
            .first()
        )
        serializer = self.get_serializer(refreshed)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @extend_schema(
        responses=inline_serializer(
            name="FileViewerCapabilities",
            fields={
                "structure": serializers.BooleanField(),
                "map": serializers.BooleanField(),
            },
        )
    )
    @action(detail=True, methods=["get"], url_path="viewer-capabilities")
    def viewer_capabilities(self, request, pk=None):
        from core.services.document_parsers.constants import (
            PARSER_DOCLING,
            PARSER_NOTEBOOK,
        )
        from files.constants import DocumentProcessingMode

        file_obj = self.get_object()
        document = file_obj.document_model or {}
        # Requested Advanced mode can fall back to Basic extraction. Only expose
        # rich views when the persisted result actually contains structure.
        structured = (
            file_obj.processing_mode != DocumentProcessingMode.BASIC
            and file_obj.parser_name in {PARSER_DOCLING, PARSER_NOTEBOOK}
            and document.get("parser") == file_obj.parser_name
            and bool(document.get("elements"))
        )
        return Response(
            {
                "structure": structured,
                "map": structured
                or DocumentChunk.objects.filter(file=file_obj).exists(),
            }
        )

    @extend_schema(request=FileReprocessingSerializer, responses={202: FileSerializer})
    @action(
        detail=True,
        methods=["post"],
        url_path="reprocess",
        parser_classes=[CamelCaseJSONParser],
    )
    def reprocess(self, request, pk=None):
        file = self.get_object()
        serializer = FileReprocessingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            file = DocumentReprocessingService().start(
                DocumentReprocessingCommand(
                    file.pk, request.user.pk, **serializer.validated_data
                )
            )
        except File.DoesNotExist:
            raise Http404
        except ReprocessingUnavailable as error:
            return Response({"detail": str(error)}, status=status.HTTP_409_CONFLICT)
        except ReprocessingQueueError as error:
            return Response(
                {"detail": str(error)}, status=status.HTTP_503_SERVICE_UNAVAILABLE
            )
        return Response(self.get_serializer(file).data, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=["get"], url_path="structure")
    def structure(self, request, pk=None):
        """
        Return the parsed document model for a file.

        Elements come back in reading order with their label, page and bounding
        box. Pass ``?page_no=N`` to narrow to a single page, which is what the
        page-by-page structure view uses instead of shipping every element.

        Response: {"id", "parser", "counts", "outline", "elements", "needsOcr"}
        """
        file_obj = self.get_object()

        page_no = request.query_params.get("page_no")
        try:
            page_no = int(page_no) if page_no is not None else None
        except (TypeError, ValueError):
            raise ValidationError({"page_no": "Must be an integer."})

        serializer = FileStructureSerializer(file_obj, context={"page_no": page_no})
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="map")
    def document_map(self, request, pk=None):
        """
        Return the document map for a file: the section tree derived from the
        parsed headings, the embedded chunks with their page and section, and
        the in-document references between chunks.

        Response: {"id", "name", "structured", "sections", "chunks", "references", "counts"}
        """
        return Response(
            DocumentMapService.build_map(self.get_object()), status=status.HTTP_200_OK
        )

    @action(
        detail=True,
        methods=["get"],
        url_path=r"map/chunks/(?P<chunk_index>\d+)",
    )
    def document_map_chunk(self, request, pk=None, chunk_index=None):
        """Return the complete stored text for one chunk in the Map tab."""
        try:
            payload = DocumentMapService.build_chunk_detail(
                self.get_object(), int(chunk_index)
            )
        except DocumentChunk.DoesNotExist as error:
            raise Http404("Chunk not found.") from error
        return Response(payload, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="index-health")
    def index_health(self, request, pk=None):
        """
        Compare the chunks this file should have in its search index with the
        chunk identities the vector database holds right now.

        Response: {"state", "expected", "present", "missingCount", "missingChunks",
        "unexpected", "generation", "backend", "checkedAt", "error"}
        """
        return Response(
            check_index_health(self.get_object()).as_dict(), status=status.HTTP_200_OK
        )

    @action(detail=True, methods=["get"], url_path="processing-journey")
    def processing_journey(self, request, pk=None):
        """Return persisted attempts, stage timings, and failure attribution."""
        serializer = FileProcessingJourneySerializer(self.get_object())
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="element-image")
    def element_image(self, request, pk=None):
        """
        Render one element of a document as an image.

        Takes `?order=N`, the element's reading-order index from the structure
        endpoint, and crops that region out of the original using the page and
        bounding box the parser recorded. Nothing is stored — the crop is
        rendered on demand.
        """
        file_obj = self.get_object()

        try:
            order = int(request.query_params.get("order", ""))
        except (TypeError, ValueError):
            raise ValidationError({"order": "Must be an integer."})

        try:
            image = DocumentCropService().crop_element(file_obj, order)
        except ElementNotFound as error:
            return Response({"error": str(error)}, status=status.HTTP_404_NOT_FOUND)
        except Exception as error:
            logger.error(f"Could not crop element {order} of file {pk}: {error}")
            return Response(
                {"error": "Could not render this region"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        response = HttpResponse(image, content_type=CROP_CONTENT_TYPE)
        # The crop is a pure function of the file and the element, and the
        # document model never changes once parsed.
        response["Cache-Control"] = "private, max-age=86400"
        return response

    @action(detail=True, methods=["get"], url_path="shares")
    def shares(self, request, pk=None):
        """
        List all users a file has been specifically shared with (excludes public share).

        Response: {"shares": [{"id": 7, "email": "...", "name": "Alex Chen"}]}
        """
        file_obj = self.get_object()
        specific_shares = FileShare.objects.filter(
            file=file_obj, shared_with__isnull=False
        ).select_related("shared_with")

        shares_data = []
        for share in specific_shares:
            u = share.shared_with
            shares_data.append(
                {
                    "id": u.id,
                    "email": u.email,
                    "name": u.get_full_name().strip() or u.email,
                }
            )

        return Response({"shares": shares_data}, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"], url_path="shared")
    def shared(self, request):
        """
        List SyftBox files shared with the current user (directly or publicly).

        Each file entry includes a `shared_by` object (null when shared publicly).
        """
        # Fetch all relevant share records in one query
        share_qs = (
            FileShare.objects.filter(Q(shared_with=request.user) | Q(shared_with=None))
            .exclude(shared_by=request.user)
            .select_related("shared_by")
        )

        # Build file_id → share mapping; prefer direct share over public share
        file_share_map = {}
        for share in share_qs:
            fid = share.file_id
            if fid not in file_share_map or share.shared_with is not None:
                file_share_map[fid] = share

        files = (
            File.active_objects.filter(id__in=file_share_map.keys())
            .annotate(
                is_shared_by_me=Value(False, output_field=BooleanField()),
                is_shared_publicly=Exists(
                    FileShare.objects.filter(file=OuterRef("pk"), shared_with=None)
                ),
            )
            .order_by(Lower("name"))
        )

        results = []
        for file in files:
            file_data = self.get_serializer(file).data
            share = file_share_map.get(file.id)
            if share and share.shared_with is not None:
                sharer = share.shared_by
                full_name = sharer.get_full_name().strip() or sharer.email
                name_parts = full_name.split()
                initials = "".join(p[0].upper() for p in name_parts if p)[:2]
                file_data["shared_by"] = {
                    "id": sharer.id,
                    "name": full_name,
                    "initials": initials,
                }
            else:
                file_data["shared_by"] = None
            results.append(file_data)

        return Response({"results": results}, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="import")
    def import_file(self, request, pk=None):
        """
        Import (copy) a shared SyftBox file into the current user's account.

        Creates a new File record in the importer's SyftBox storage with
        source_file set to the original for lineage tracking.
        Re-enqueues embedding processing for the copy.
        """
        if request.user.storage_backend != StorageBackendChoice.SYFTBOX:
            return Response(
                {"error": "Only users with SyftBox storage can import shared files."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            original = File.active_objects.get(pk=pk)
        except File.DoesNotExist:
            return Response(
                {"error": "File not found."}, status=status.HTTP_404_NOT_FOUND
            )

        if original.user == request.user:
            return Response(
                {"error": "You cannot import your own file."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Verify the requesting user has access via a FileShare record
        has_access = (
            FileShare.objects.filter(file=original)
            .filter(Q(shared_with=request.user) | Q(shared_with=None))
            .exists()
        )
        is_publicly_shared = FileShare.objects.filter(
            file=original, shared_with=None
        ).exists()

        if not has_access:
            return Response(
                {"error": "This file has not been shared with you."},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            if original.storage_backend == StorageBackendChoice.SYFTBOX:
                owner_storage = SyftBoxStorage(user_email=original.user.email)
                syftbox_key = owner_storage._build_file_path(original.file.name)
                access_token = self._get_import_access_token(
                    request, is_publicly_shared
                )
                file_bytes = SyftBoxFileService().download(access_token, syftbox_key)
            else:
                file_bytes = read_file_bytes(original)
        except Exception as e:
            logger.error(f"Failed to read source file {original.id}: {e}")
            return Response(
                {"error": "Could not read source file from storage."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        try:
            new_file = copy_file_to_user(original, request.user, file_bytes)
        except Exception as e:
            logger.error(
                f"Failed to save imported file for user {request.user.id}: {e}"
            )
            return Response(
                {"error": "Failed to save file to your storage."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        new_file.is_shared_by_me = False
        new_file.is_shared_publicly = False
        serializer = self.get_serializer(new_file)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


# Types a browser renders without running code. Anything else (HTML, SVG, XML,
# scripts) could execute as DARE if opened, so it is sent as plain text.
INLINE_CONTENT_TYPES = {
    "application/pdf",
    "application/json",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/bmp",
    "text/plain",
    "text/csv",
    "text/markdown",
}
_ACTIVE_CONTENT_MARKERS = ("html", "xml", "svg", "javascript", "ecmascript")


def viewable_content_type(content_type: str) -> tuple[str, bool]:
    """The type to serve a stored file as, and whether it may open inline."""
    if content_type in INLINE_CONTENT_TYPES or content_type.startswith(
        ("audio/", "video/")
    ):
        return content_type, True
    if any(marker in content_type for marker in _ACTIVE_CONTENT_MARKERS):
        return "text/plain", False
    return content_type, False


class FileViewAPIView(APIView):
    permission_classes = [IsAuthenticated, IsOwner]

    def get(self, request, file_id):
        """
        Serve the actual file for viewing with proper content type headers.

        Uses DynamicStorageFileField which automatically routes to the correct
        storage backend (local or SyftBox) based on the file's storage_backend field.
        """
        logger.info(f"File view request - User: {request.user}, File ID: {file_id}")

        try:
            # Get the file object with proper ownership check
            try:
                file_obj = File.active_objects.get(id=file_id, user=request.user)
            except File.DoesNotExist:
                # Fallback: allow access if file belongs to a published conversation
                file_obj = File.active_objects.filter(
                    id=file_id, message__conversation__is_published=True
                ).first()

                if not file_obj:
                    raise File.DoesNotExist()

            # Ensure the stored bytes are complete. NEEDS_OCR counts: a scanned
            # PDF is a perfectly good document to look at, it just has no text
            # to embed, and refusing to display it hides the very pages the
            # user needs to see.
            if file_obj.status not in VIEWABLE_FILE_STATUSES:
                return Response(
                    {"error": "File is not ready for viewing"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            file_name = file_obj.file.name

            content_type, _ = mimetypes.guess_type(file_name)
            if not content_type:
                ext = os.path.splitext(file_name)[1].lower()
                if ext == ".pdf":
                    content_type = "application/pdf"
                elif ext in [".txt", ".md"]:
                    content_type = "text/plain"
                elif ext in [".docx", ".doc"]:
                    content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                else:
                    content_type = "application/octet-stream"

            try:
                if file_obj.storage_backend == StorageBackendChoice.SYFTBOX:
                    file_obj.file.open("rb")
                else:
                    if not file_obj.file.exists():
                        raise FileNotFoundError("File not found in storage")
                    file_obj.file.open("rb")
            except Exception as exc:
                raise FileNotFoundError("File not found in storage") from exc

            content_type, inline = viewable_content_type(content_type)
            response = FileResponse(
                file_obj.file,
                content_type=content_type,
                as_attachment=not inline,
                filename=file_obj.name or os.path.basename(file_name),
            )

            # Set CORS headers
            response["Access-Control-Allow-Origin"] = "*"
            response["Access-Control-Allow-Methods"] = "GET"
            response["Access-Control-Allow-Headers"] = "Authorization, Content-Type"

            return response

        except File.DoesNotExist:
            return Response(
                {"error": "File not found"}, status=status.HTTP_404_NOT_FOUND
            )
        except FileNotFoundError:
            return Response(
                {"error": "File not found in storage"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception as e:
            logger.error(f"Error in FileViewAPIView: {str(e)}")
            return Response(
                {"error": f"Error accessing file: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class TagViewSet(viewsets.ModelViewSet):
    serializer_class = TagSerializer
    permission_classes = [IsAuthenticated, IsOwner]

    def get_queryset(self):
        user = self.request.user
        return (
            Tag.objects.filter(Q(user=user) | Q(user=None))
            .annotate(
                file_count=Count(
                    "files",
                    filter=Q(
                        files__user=user, files__is_deleted=False, files__is_active=True
                    ),
                )
            )
            .order_by("label")
        )

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class FolderViewSet(viewsets.ModelViewSet):
    serializer_class = FolderSerializer
    permission_classes = [IsAuthenticated, IsOwner]
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    def get_queryset(self):
        return (
            Folder.objects.filter(user=self.request.user)
            .prefetch_related(
                Prefetch(
                    "files",
                    queryset=File.active_objects.select_related(
                        "ocr_request"
                    ).prefetch_related("tags"),
                )
            )
            .annotate(
                file_count=Count(
                    "files", filter=Q(files__is_deleted=False, files__is_active=True)
                )
            )
            .order_by(Lower("name"))
        )

    def get_permissions(self):
        permissions = super().get_permissions()
        if self.action == "create":
            permissions.append(IsRagEnabled())
        return permissions

    def create(self, request):
        """
        Create a folder and optionally upload files to it.
        Supports both:
        1. Creating empty folder: {"name": "folder_name"}
        2. Creating folder with files: {"name": "folder_name", "files": [...], "names": [...]}
        """
        folder_name = request.data.get("name")
        if not folder_name:
            return Response(
                {"error": "Folder name is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if Folder.objects.filter(name=folder_name, user=request.user).exists():
            return Response(
                {"error": "A folder with this name already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        uploaded_files = (
            request.FILES.getlist("files") if hasattr(request.FILES, "getlist") else []
        )
        file_names = (
            request.data.get("names", [])
            if isinstance(request.data.get("names"), list)
            else (
                request.data.getlist("names", [])
                if hasattr(request.data, "getlist")
                else []
            )
        )

        if not uploaded_files:
            folder = Folder.objects.create(name=folder_name, user=request.user)
            serializer = self.get_serializer(folder)
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        tags_data = request.data.get("tags", "[]")
        if isinstance(tags_data, list):
            tags_data = json.dumps(tags_data)
        tag_ids = FileUploadService.parse_tags(tags_data)

        try:
            folder, file_instances = FileUploadService.upload_folder_with_files(
                folder_name, uploaded_files, file_names, request.user, tag_ids
            )
            serializer = self.get_serializer(folder)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response(
                {"error": f"Error creating folder with files: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    def perform_update(self, serializer):
        serializer.save(user=self.request.user)

    @action(detail=True, methods=["post"], url_path="add-files")
    def add_files(self, request, pk=None):
        folder = self.get_object()
        file_ids = request.data.get("fileIds", [])

        files = File.active_objects.filter(id__in=file_ids, user=request.user)
        folder.files.add(*files)

        return Response({"status": "files added to folder"})

    @action(detail=True, methods=["post"], url_path="remove-files")
    def remove_files(self, request, pk=None):
        folder = self.get_object()
        file_ids = request.data.get("fileIds", [])

        files = File.active_objects.filter(id__in=file_ids, user=request.user)
        folder.files.remove(*files)

        return Response({"status": "files removed from folder"})


# ============================================================================
# Internal API - Inter-service Communication
# ============================================================================


class InternalFileUploadView(APIView):
    """
    Internal endpoint for inter-service file upload.

    Allows socraticbots-backend to upload files on behalf of users without
    requiring a user JWT token. Used for webhook-triggered transcript uploads.

    Authenticated via X-Internal-Key header (shared secret).
    """

    permission_classes = [AllowAny]
    parser_classes = (MultiPartParser, FormParser)

    def post(self, request) -> Response:
        """
        Upload file(s) on behalf of a user.

        Request body:
            - user_id: Target user's ID (required)
            - files: File(s) to upload (required)
            - names: Filename(s) for the uploaded files (optional)
            - tags: JSON array of tag IDs (optional)
            - tag_labels: JSON array of tag label strings (optional, creates tags if needed)

        Returns:
            List of created file objects
        """
        # Verify internal key
        internal_key = request.headers.get("X-Internal-Key", "")
        expected_key = getattr(settings, "DARE_INTERNAL_KEY", "")

        if not internal_key or internal_key != expected_key:
            logger.warning("Internal file upload: Invalid or missing internal key")
            return Response({"error": "Unauthorized"}, status=status.HTTP_403_FORBIDDEN)

        # Get target user
        user_id = request.data.get("user_id")
        if not user_id:
            return Response(
                {"error": "user_id is required"}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response(
                {"error": f"User with id {user_id} not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Get uploaded files
        uploaded_files = request.FILES.getlist("files")
        if not uploaded_files:
            return Response(
                {"error": "No files uploaded"}, status=status.HTTP_400_BAD_REQUEST
            )

        # What producing the file cost (a Socratic Bots voice session); charged
        # to the user once the file is stored.
        cost_usd = None
        if request.data.get("cost_usd"):
            try:
                cost_usd = Decimal(request.data["cost_usd"])
            except InvalidOperation:
                return Response(
                    {"error": "cost_usd must be a number"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not cost_usd.is_finite() or cost_usd < 0:
                return Response(
                    {"error": "cost_usd must be zero or more"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        try:
            usage_tokens = {
                field: int(request.data[field])
                for field in ("input_tokens", "output_tokens")
                if request.data.get(field) not in (None, "")
            }
        except ValueError:
            return Response(
                {"error": "input_tokens and output_tokens must be whole numbers"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Get optional parameters
        file_names = (
            request.data.getlist("names") if hasattr(request.data, "getlist") else []
        )
        tags_data = request.data.get("tags", "[]")
        tag_ids = FileUploadService.parse_tags(tags_data)

        # Support tag_labels: create-or-get tags by label string
        tag_labels_data = request.data.get("tag_labels", "[]")
        try:
            tag_labels = json.loads(tag_labels_data) if tag_labels_data else []
        except json.JSONDecodeError:
            tag_labels = []
        for label in tag_labels:
            tag, _ = Tag.objects.get_or_create(label=label, defaults={"user": user})
            if tag.id not in tag_ids:
                tag_ids.append(tag.id)

        try:
            file_instances = FileUploadService.upload_files(
                uploaded_files, file_names, user, tag_ids
            )
            serializer = FileSerializer(file_instances, many=True)
            logger.info(
                f"Internal file upload: {len(file_instances)} file(s) "
                f"uploaded for user {user_id}"
            )
            if cost_usd:
                WalletService.record_voice_usage(
                    user,
                    cost_usd,
                    request.data.get("cost_description") or "Voice session",
                    llm_name=request.data.get("model_name", "")[:255],
                    **usage_tokens,
                )
            return Response(serializer.data, status=status.HTTP_201_CREATED)

        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            logger.error(f"Internal file upload error: {str(e)}")
            return Response(
                {"error": f"Error uploading files: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
