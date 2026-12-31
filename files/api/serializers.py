from django.contrib.auth import get_user_model
from rest_framework import serializers

from config import env
from core.config.document_parsing import HEADING_LABELS
from files.services.document_reprocessing_service import failed_image_count

from ..constants import DocumentProcessingMode, DocumentReprocessingAction, FileStatus
from ..models import DocumentOcrRequest, File, FileShare, Folder, Tag

User = get_user_model()


class DocumentOcrRequestSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    selectable_pages = serializers.SerializerMethodField()
    automatic_page_limit = serializers.SerializerMethodField()
    remaining_pages = serializers.SerializerMethodField()
    can_continue = serializers.SerializerMethodField()

    class Meta:
        model = DocumentOcrRequest
        fields = [
            "status",
            "status_label",
            "detected_pages",
            "page_limit",
            "max_page_limit",
            "selectable_pages",
            "automatic_page_limit",
            "processed_pages",
            "remaining_pages",
            "can_continue",
            "estimated_cost_per_page",
            "model_identifier",
            "approved_at",
        ]

    @staticmethod
    def get_selectable_pages(obj):
        return min(max(obj.detected_pages - obj.processed_pages, 0), obj.max_page_limit)

    @staticmethod
    def get_automatic_page_limit(obj):
        return min(
            int(env.DOCUMENT_OCR_AUTO_PAGE_LIMIT),
            max(obj.detected_pages - obj.processed_pages, 0),
        )

    @staticmethod
    def get_remaining_pages(obj):
        return max(obj.detected_pages - obj.processed_pages, 0)

    @staticmethod
    def get_can_continue(obj):
        return obj.status == "partial" and obj.processed_pages < obj.detected_pages


class DocumentOcrApprovalSerializer(serializers.Serializer):
    page_limit = serializers.IntegerField(min_value=1)
    model_identifier = serializers.CharField(
        required=False, allow_blank=True, default=""
    )


class VisionModelCandidateSerializer(serializers.Serializer):
    identifier = serializers.CharField()
    name = serializers.CharField()
    estimated_cost_per_page = serializers.DecimalField(max_digits=12, decimal_places=8)
    recommended = serializers.BooleanField()


class VisionModelSelectionSerializer(serializers.Serializer):
    model_identifier = serializers.CharField(allow_blank=True)


class FileReprocessingSerializer(serializers.Serializer):
    model_identifier = serializers.CharField(required=False, max_length=255)
    action = serializers.ChoiceField(choices=DocumentReprocessingAction.choices)
    processing_mode = serializers.ChoiceField(
        choices=DocumentProcessingMode.choices, required=False
    )

    def validate(self, attrs):
        if (
            attrs["action"] == DocumentReprocessingAction.REPARSE
            and "processing_mode" not in attrs
        ):
            raise serializers.ValidationError(
                {"processing_mode": "Choose Basic or Advanced."}
            )
        if (
            attrs["action"] == DocumentReprocessingAction.RETRY_IMAGES
            and "processing_mode" in attrs
        ):
            raise serializers.ValidationError(
                {
                    "processing_mode": "Image retries retain the existing processing mode."
                }
            )
        return attrs


class FileUploadOptionsSerializer(serializers.Serializer):
    processing_mode = serializers.ChoiceField(
        choices=DocumentProcessingMode.choices,
        default=DocumentProcessingMode.ADVANCED,
    )
    # The uploader's folder to save the files into; the view scopes it.
    folder_id = serializers.IntegerField(required=False)


class FileSerializer(serializers.ModelSerializer):
    size = serializers.SerializerMethodField()
    user = serializers.PrimaryKeyRelatedField(read_only=True)
    tags = serializers.PrimaryKeyRelatedField(
        queryset=Tag.objects.all(), many=True, required=False
    )
    status = serializers.ChoiceField(
        choices=FileStatus.choices, default=FileStatus.PROCESSING
    )
    job_id = serializers.CharField(read_only=True, allow_null=True)
    error_message = serializers.CharField(read_only=True, allow_null=True)
    source_file = serializers.PrimaryKeyRelatedField(read_only=True)
    # Populated via queryset annotations (Exists subquery) to avoid N+1
    is_shared_by_me = serializers.BooleanField(read_only=True, default=False)
    is_shared_publicly = serializers.BooleanField(read_only=True, default=False)
    processing_mode = serializers.CharField(read_only=True)
    parser_name = serializers.CharField(read_only=True, allow_null=True)
    # Headline counts only. The elements themselves are large, so the full
    # document model is served by the dedicated `structure` endpoint.
    failed_image_count = serializers.SerializerMethodField()
    # Tokens of the whole text; None until a count is saved.
    text_tokens = serializers.IntegerField(
        source="token_counts.o200k", read_only=True, default=None
    )
    structure_counts = serializers.SerializerMethodField()
    ocr = serializers.SerializerMethodField()

    class Meta:
        model = File
        fields = [
            "id",
            "user",
            "name",
            "file",
            "file_type",
            "size",
            "tags",
            "job_id",
            "status",
            "processing_stage",
            "vector_db_source",
            "error_message",
            "is_media",
            "media_type",
            "is_generated",
            "generation_prompt",
            "revised_prompt",
            "generation_params",
            "source_file",
            "storage_backend",
            "is_shared_by_me",
            "is_shared_publicly",
            "page_count",
            "text_tokens",
            "pages_without_text",
            "parser_name",
            "processing_mode",
            "structure_counts",
            "failed_image_count",
            "ocr",
            "created_at",
            "updated_at",
        ]

    def get_failed_image_count(self, obj) -> int:
        return failed_image_count(obj)

    def get_structure_counts(self, obj):
        """Pages, sections, tables and pictures — or None if never parsed."""
        return (obj.document_model or {}).get("counts") or None

    def get_ocr(self, obj):
        try:
            request = obj.ocr_request
        except DocumentOcrRequest.DoesNotExist:
            return None
        return DocumentOcrRequestSerializer(request).data

    def get_size(self, obj):
        if not obj.file:
            return None

        try:
            return obj.file.size
        except (FileNotFoundError, OSError, ValueError):
            return None

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data.get("file_type"):
            display_type = data["file_type"].split("/")[-1]
            data["file_type"] = display_type
        return data

    def create(self, validated_data):
        validated_data["user"] = self.context["request"].user
        file_instance = File.active_objects.create(**validated_data)
        return file_instance


class AttachedFileSerializer(FileSerializer):
    """A file as a chat message shows it.

    The two counts are read out of the whole parsed document, which a chat
    never displays and which costs about a megabyte per file to load.
    """

    structure_counts = None
    failed_image_count = None

    class Meta(FileSerializer.Meta):
        fields = [
            name
            for name in FileSerializer.Meta.fields
            if name not in ("structure_counts", "failed_image_count")
        ]


class FileStructureSerializer(serializers.ModelSerializer):
    """The parsed document model for one file.

    Elements are returned in reading order. Each carries the label the parser
    assigned it, the page it sits on and — for pictures — the caption that was
    linked to it, so the frontend can render the structure without inferring
    anything from the raw text.
    """

    parser = serializers.CharField(source="parser_name", read_only=True)
    counts = serializers.SerializerMethodField()
    outline = serializers.SerializerMethodField()
    elements = serializers.SerializerMethodField()
    has_text = serializers.SerializerMethodField()
    needs_ocr = serializers.SerializerMethodField()
    enrichment = serializers.SerializerMethodField()
    page_enrichments = serializers.SerializerMethodField()

    class Meta:
        model = File
        fields = [
            "id",
            "name",
            "status",
            "parser",
            "page_count",
            "pages_without_text",
            "counts",
            "outline",
            "elements",
            "has_text",
            "needs_ocr",
            "enrichment",
            "page_enrichments",
        ]

    def get_counts(self, obj):
        return (obj.document_model or {}).get("counts", {})

    def get_outline(self, obj):
        return [
            {
                "order": element.get("order"),
                "page_no": element.get("page_no"),
                "text": element.get("text", ""),
            }
            for element in self._elements(obj)
            if element.get("label") in HEADING_LABELS and element.get("text")
        ]

    def get_elements(self, obj):
        """Elements, optionally narrowed to a single page via ``?page_no=``."""
        page_no = self.context.get("page_no")
        elements = self._elements(obj)
        if page_no is None:
            return elements
        return [element for element in elements if element.get("page_no") == page_no]

    def get_has_text(self, obj):
        """Whether any embeddable content was recovered, parsed or transcribed."""
        return bool(self.get_counts(obj).get("content_chars") or obj.extracted_text)

    def get_needs_ocr(self, obj):
        return obj.needs_ocr

    def get_enrichment(self, obj):
        return (obj.document_model or {}).get("enrichment", {})

    def get_page_enrichments(self, obj):
        rows = (obj.document_model or {}).get("page_enrichments", [])
        page_no = self.context.get("page_no")
        if page_no is None:
            # Overview omits full transcriptions; a page_no fetch returns the complete Markdown.
            return [
                {
                    key: value
                    for key, value in row.items()
                    if key != "transcription_markdown"
                }
                for row in rows
            ]
        return [row for row in rows if row.get("page_no") == page_no]

    @staticmethod
    def _elements(obj):
        return (obj.document_model or {}).get("elements", [])


class FileProcessingJourneySerializer(serializers.ModelSerializer):
    """Compact metadata for the file viewer's processing timeline."""

    status_label = serializers.CharField(source="get_status_display", read_only=True)
    stage_label = serializers.CharField(
        source="get_processing_stage_display", read_only=True
    )
    journey = serializers.SerializerMethodField()

    class Meta:
        model = File
        fields = [
            "id",
            "name",
            "status",
            "status_label",
            "processing_stage",
            "stage_label",
            "error_message",
            "parser_name",
            "page_count",
            "journey",
            "created_at",
            "updated_at",
        ]

    @staticmethod
    def get_journey(obj):
        return obj.processing_journey or {"version": 1, "attempts": []}


MAX_BULK_FILES = 500


class FileIdsSerializer(serializers.Serializer):
    file_ids = serializers.ListField(
        child=serializers.IntegerField(), min_length=1, max_length=MAX_BULK_FILES
    )


class DeletedFileSerializer(serializers.ModelSerializer):
    """A soft-deleted file in Recently deleted."""

    deleted_at = serializers.DateTimeField(source="updated_at", read_only=True)

    class Meta:
        model = File
        fields = ("id", "name", "file_type", "size", "deleted_at")
        read_only_fields = fields


class BulkTagSerializer(serializers.Serializer):
    file_ids = serializers.ListField(
        child=serializers.IntegerField(), min_length=1, max_length=MAX_BULK_FILES
    )
    tag_ids = serializers.ListField(
        child=serializers.IntegerField(), min_length=1, max_length=50
    )


class FileTagsSerializer(serializers.ModelSerializer):
    class Meta:
        model = File
        fields = ["id", "tags"]


class ContentSearchQuerySerializer(serializers.Serializer):
    q = serializers.CharField(min_length=3, max_length=200)

    def validate_q(self, value: str) -> str:
        # Snippets are cut from whitespace-collapsed text, so match the same way.
        collapsed = " ".join(value.split())
        if len(collapsed) < 3:
            raise serializers.ValidationError("Enter at least 3 characters.")
        return collapsed


class ContentMatchSerializer(serializers.Serializer):
    file_id = serializers.IntegerField()
    snippet = serializers.CharField()
    page = serializers.IntegerField(allow_null=True)


class TagSerializer(serializers.ModelSerializer):
    file_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Tag
        fields = ["id", "user", "label", "file_count"]


class FolderSerializer(serializers.ModelSerializer):
    file_count = serializers.IntegerField(read_only=True)
    user = serializers.PrimaryKeyRelatedField(read_only=True)
    files = FileSerializer(many=True, read_only=True)

    class Meta:
        model = Folder
        fields = ["id", "user", "name", "files", "file_count", "updated_at"]

    def validate_name(self, value):
        others = Folder.objects.filter(user=self.context["request"].user, name=value)
        if self.instance:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError(
                "A folder with this name already exists."
            )
        return value

    def create(self, validated_data):
        file_ids = self.initial_data.get("files", [])
        validated_data["user"] = self.context["request"].user
        folder_instance = Folder.objects.create(**validated_data)
        if file_ids:
            files = File.active_objects.filter(
                id__in=file_ids, user=self.context["request"].user
            )
            folder_instance.files.add(*files)
        return folder_instance

    def update(self, instance, validated_data):
        file_ids = self.initial_data.get("files", None)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if file_ids is not None:
            files = File.active_objects.filter(
                id__in=file_ids, user=self.context["request"].user
            )
            instance.files.set(files)

        return instance


class FileShareSerializer(serializers.ModelSerializer):
    shared_by = serializers.PrimaryKeyRelatedField(read_only=True)
    shared_with = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        allow_null=True,
        required=False,
    )

    class Meta:
        model = FileShare
        fields = ["id", "file", "shared_by", "shared_with", "created_at"]
        read_only_fields = ["id", "file", "shared_by", "created_at"]
