import logging

from django.contrib.contenttypes.models import ContentType
from djangorestframework_camel_case.util import underscoreize
from rest_framework import serializers

from common.emails import mask_email
from conversations.models import LLM
from files.models import File
from mcp.api.serializers import MCPServerSelectionField
from prompts.services import PromptService
from workflows.constants import WorkflowRunStepStatus
from workflows.handlers.utils import MetadataKey
from workflows.handlers.utils.constants import NodeType
from workflows.models import (
    ChatOutputNodeData,  # Graph-driven models
    FileNodeData,
    NotesNodeData,
    PrefetchedNodeFileRelations,
    StartNodeData,
    StepNodeData,
    StructuredOutputNodeData,
    Workflow,
    WorkflowEdge,
    WorkflowNode,
    WorkflowRun,
    build_prefetched_node_file_relations,
)
from workflows.services import NodeExecutionStateBuilder

logger = logging.getLogger(__name__)


# ==========================================
# SHARED HELPER FUNCTIONS
# ==========================================


def _get_workflow_title(obj):
    """Get workflow title from related workflow."""
    return obj.workflow.title if obj.workflow else None


def _get_workflow_description(obj):
    """Get workflow description from related workflow."""
    return obj.workflow.description if obj.workflow else None


class WorkflowSerializer(serializers.ModelSerializer):
    """Clean graph-driven workflow serializer - no legacy support."""

    user = serializers.SerializerMethodField()
    nodes = serializers.SerializerMethodField()
    edges = serializers.SerializerMethodField()
    latest_run = serializers.SerializerMethodField()
    owner_username = serializers.SerializerMethodField()
    is_forked = serializers.SerializerMethodField()
    can_share = serializers.SerializerMethodField()

    # Dynamic properties from StartNodeData
    title = serializers.ReadOnlyField()
    description = serializers.ReadOnlyField()
    mode = serializers.ReadOnlyField()
    viewport = serializers.ReadOnlyField()

    class Meta:
        model = Workflow
        fields = [
            "id",
            "user",
            "version",
            "parent",
            "created_at",
            "viewport_x",
            "viewport_y",
            "viewport_zoom",
            "manual_mode_enabled",
            "output_display_mode",
            "display_order",
            "is_published",
            "published_at",
            "is_forked",
            "can_share",
            "owner_username",
            "nodes",
            "edges",
            "latest_run",
            "title",
            "description",
            "mode",
            "viewport",
        ]
        read_only_fields = [
            "id",
            "created_at",
            "user",
            "nodes",
            "edges",
            "title",
            "description",
            "mode",
            "viewport",
            "parent",
            "is_published",
            "published_at",
            "is_forked",
            "can_share",
            "owner_username",
        ]

    def _read_by_owner(self, obj: Workflow) -> bool:
        return obj.user_id == self.context["request"].user.id

    def get_user(self, obj: Workflow) -> str | None:
        """The owner's address, for the owner only."""
        return obj.user.email if self._read_by_owner(obj) else None

    def get_owner_username(self, obj: Workflow) -> str:
        """Get the display name of the workflow owner for library views."""
        return obj.user.get_full_name() or mask_email(obj.user.email)

    def get_is_forked(self, obj: Workflow) -> bool:
        """Return True if this workflow is a copy of another user's workflow."""
        return obj.forked_from_user_id is not None

    def get_can_share(self, obj: Workflow) -> bool:
        """Return True when the workflow is not a cross-user fork."""
        return obj.forked_from_user_id is None

    def get_latest_run(self, obj):
        """Get the latest workflow run with nodeStates for O(1) node access.

        A published workflow shares its steps, never what its owner ran through it.

        Uses prefetched '_prefetched_runs' from viewset queryset to avoid N+1.
        Falls back to a direct query if prefetch is missing (e.g. after create).
        """
        if not self._read_by_owner(obj):
            return None
        prefetched_runs = getattr(obj, "_prefetched_runs", None)
        if prefetched_runs is not None:
            latest_run = prefetched_runs[0] if prefetched_runs else None
        else:
            latest_run = (
                WorkflowRun.active_objects.filter(workflow=obj)
                .order_by("-created_at")
                .first()
            )

        if latest_run:
            return WorkflowRunV2Serializer(latest_run).data
        return None

    def get_nodes(self, obj):
        """Serialize workflow nodes to React Flow format."""
        nodes = list(obj.nodes.all())
        node_file_relations = build_prefetched_node_file_relations(nodes)
        return WorkflowNodeSerializer(
            nodes,
            many=True,
            context={
                **self.context,
                "node_file_relations": node_file_relations,
            },
        ).data

    def get_edges(self, obj):
        """Serialize workflow edges to React Flow format."""
        return WorkflowEdgeSerializer(obj.edges.all(), many=True).data

    def create(self, validated_data):
        """Create workflow using graph-driven architecture only."""
        return Workflow.active_objects.create(**validated_data)

    def update(self, instance, validated_data):
        """Update workflow fields only - nodes/edges handled via separate APIs."""
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


# ==========================================
# NEW GRAPH-DRIVEN ARCHITECTURE SERIALIZERS
# ==========================================


class OwnedFilesMixin:
    """Accepts only files of the workflow's owner, passed as ``context["owner"]``."""

    owned_file_fields = ()

    def get_fields(self):
        fields = super().get_fields()
        files = File.active_objects.filter(user=self.context["owner"])
        for name in self.owned_file_fields:
            fields[name].child_relation.queryset = files
        return fields


class SelectablePromptField(serializers.PrimaryKeyRelatedField):
    """A prompt the workflow's owner, passed as ``context["owner"]``, may use."""

    def get_queryset(self):
        return PromptService.selectable_by(self.context["owner"])


class StepNodeDataSerializer(OwnedFilesMixin, serializers.ModelSerializer):
    owned_file_fields = ("content_files", "embedding_files")

    # Make fields explicitly optional for save operations
    prompt = SelectablePromptField(required=False, allow_null=True)
    llm = serializers.PrimaryKeyRelatedField(
        queryset=LLM.objects.all(),
        required=False,
        allow_null=True,
    )
    mcp_servers = MCPServerSelectionField(many=True, required=False)

    class Meta:
        model = StepNodeData
        fields = [
            "label",
            "agent",
            "prompt",
            "content_files",
            "embedding_files",
            "tags",
            "llm",
            "max_tokens",
            "temperature",
            "max_context_snippets",
            "document_similarity_threshold",
            "use_previous_step_files",
            "use_previous_step_embeddings",
            "use_previous_context",
            "text_input",
            "enable_web_search",
            "rag_mode",
            "libraries",
            "enable_web_fetch",
            "enable_artifacts",
            "mcp_servers",
        ]


class StartNodeDataSerializer(serializers.ModelSerializer):
    class Meta:
        model = StartNodeData
        fields = ["title", "description", "mode"]


class ChatOutputNodeDataSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChatOutputNodeData
        fields = ["label", "status", "response", "error"]


class StructuredOutputNodeDataSerializer(serializers.ModelSerializer):
    routes = serializers.JSONField(required=False, allow_null=True)
    prompt = SelectablePromptField(required=False, allow_null=True)
    llm = serializers.PrimaryKeyRelatedField(
        queryset=LLM.objects.all(),
        required=False,
        allow_null=True,
    )

    class Meta:
        model = StructuredOutputNodeData
        fields = [
            "label",
            "prompt",
            "llm",
            "routes",
            "require_human_validation",
            "text_input",
        ]

    def to_representation(self, instance):
        """Include computed routes via get_routes() method."""
        data = super().to_representation(instance)
        # Always include the computed routes
        data["routes"] = instance.get_routes()
        return data


class NotesNodeDataSerializer(serializers.ModelSerializer):
    """Serializer for notes node data."""

    class Meta:
        model = NotesNodeData
        fields = ["content"]


class FileNodeDataSerializer(OwnedFilesMixin, serializers.ModelSerializer):
    """Serializer for file node data — dedicated file retrieval."""

    owned_file_fields = ("files",)

    class Meta:
        model = FileNodeData
        fields = [
            "label",
            "files",
            "retrieval_mode",
            "similarity_threshold",
            "max_results",
            "query_source",
            "text_input",
            "include_metadata",
        ]


class WorkflowEdgeSerializer(serializers.ModelSerializer):
    class Meta:
        model = WorkflowEdge
        fields = [
            "workflow",
            "edge_id",
            "edge_type",
            "source",
            "target",
            "source_handle",
            "target_handle",
            "data",
            "selected",
            "animated",
            "hidden",
            "deletable",
            "selectable",
            "z_index",
            "label",
            "style",
            "class_name",
            "marker_start",
            "marker_end",
            "path_options",
        ]

    def validate(self, data):
        """
        Validate edge connections for start node chaining.

        Logs warnings for:
        - Chat Output → Start Node connections (chaining)
        - Start Node → Start Node connections (unusual but allowed)
        """
        # Get workflow to access nodes
        workflow = data.get("workflow")
        if not workflow:
            return data

        source_id = data.get("source")
        target_id = data.get("target")

        if not source_id or not target_id:
            return data

        # Get source and target nodes
        try:
            source_node = workflow.nodes.get(node_id=source_id)
            target_node = workflow.nodes.get(node_id=target_id)
        except WorkflowNode.DoesNotExist:
            # Nodes don't exist yet, skip validation
            return data

        # Check for Chat Output → Start Node (chaining)
        if (
            source_node.node_type == NodeType.CHAT_OUTPUT
            and target_node.node_type == NodeType.START
        ):
            logger.info(
                f"Workflow chain connection detected: {source_id} (chatOutput) → "
                f"{target_id} (start). This will enable start node chaining."
            )

        # Check for Start → Start (unusual but allowed)
        if (
            source_node.node_type == NodeType.START
            and target_node.node_type == NodeType.START
        ):
            logger.warning(
                f"Start node to start node connection: {source_id} → {target_id}. "
                f"Ensure this is intentional for workflow chaining."
            )

        return data

    def to_internal_value(self, data):
        # Accept both snake_case and React Flow camelCase
        mapped = dict(data)
        # IDs/types
        if "id" in mapped and "edge_id" not in mapped:
            mapped["edge_id"] = mapped.get("id")
        if "type" in mapped and "edge_type" not in mapped:
            mapped["edge_type"] = mapped.get("type")
        # CamelCase to snake_case
        cc = {
            "sourceHandle": "source_handle",
            "targetHandle": "target_handle",
            "zIndex": "z_index",
            "className": "class_name",
            "markerStart": "marker_start",
            "markerEnd": "marker_end",
            "pathOptions": "path_options",
        }
        for ck, sk in cc.items():
            if ck in mapped and sk not in mapped:
                mapped[sk] = mapped.pop(ck)
        # Coerce class_name None -> '' because model CharField doesn't allow null
        if mapped.get("class_name", None) is None:
            mapped["class_name"] = ""
        # Coerce label None -> '' because TextField doesn't allow null by default
        if mapped.get("label", None) is None:
            mapped["label"] = ""
        # Coerce JSON-like fields None -> {}
        for jf in ["marker_start", "marker_end", "path_options", "style", "data"]:
            if jf in mapped and mapped[jf] is None:
                mapped[jf] = {}
        return super().to_internal_value(mapped)

    def to_representation(self, instance):
        """Convert to React Flow Edge format."""
        return {
            "id": instance.edge_id,
            "type": instance.edge_type,
            "source": instance.source,
            "target": instance.target,
            "sourceHandle": instance.source_handle or None,
            "targetHandle": instance.target_handle or None,
            "data": instance.data,
            "selected": instance.selected,
            "animated": instance.animated,
            "hidden": instance.hidden,
            "deletable": instance.deletable,
            "selectable": instance.selectable,
            "zIndex": instance.z_index,
            "label": instance.label or None,
            "style": instance.style,
            "className": instance.class_name or None,
            "markerStart": instance.marker_start if instance.marker_start else None,
            "markerEnd": instance.marker_end if instance.marker_end else None,
            "pathOptions": instance.path_options if instance.path_options else None,
        }


class WorkflowNodeSerializer(serializers.ModelSerializer):
    # Accept node data for creation; representation uses typed node serialization
    data = serializers.JSONField(write_only=True, required=False)

    class Meta:
        model = WorkflowNode
        fields = [
            "workflow",
            "node_id",
            "node_type",
            "position_x",
            "position_y",
            "width",
            "height",
            "selected",
            "dragging",
            "draggable",
            "selectable",
            "connectable",
            "deletable",
            "hidden",
            "source_position",
            "target_position",
            "parent_id",
            "z_index",
            "drag_handle",
            "style",
            "class_name",
            "data",
        ]

    def to_internal_value(self, data):
        # Accept both snake_case and React Flow camelCase for node fields
        mapped = dict(data)

        if "id" in mapped and "node_id" not in mapped:
            mapped["node_id"] = mapped.get("id")
        if "type" in mapped and "node_type" not in mapped:
            mapped["node_type"] = mapped.get("type")

        # Position
        if "position" in mapped:
            pos = mapped.get("position") or {}
            mapped.setdefault("position_x", pos.get("x"))
            mapped.setdefault("position_y", pos.get("y"))

        # CamelCase to snake_case
        cc = {
            "sourcePosition": "source_position",
            "targetPosition": "target_position",
            "parentId": "parent_id",
            "zIndex": "z_index",
            "dragHandle": "drag_handle",
            "className": "class_name",
        }
        for ck, sk in cc.items():
            if ck in mapped and sk not in mapped:
                mapped[sk] = mapped.pop(ck)
        # Coerce nullable-like CharFields to empty strings
        for k in ["source_position", "target_position", "drag_handle", "class_name"]:
            if mapped.get(k, None) is None:
                mapped[k] = ""

        # Label lives inside data, not on WorkflowNode. If frontend sends it at the
        # root level (backwards compat), move it into the data dict.
        if "label" in mapped:
            data = mapped.get("data") or {}
            data.setdefault("label", mapped.pop("label"))
            mapped["data"] = data

        return super().to_internal_value(mapped)

    def to_representation(self, instance):
        """Convert to React Flow Node format."""
        node_file_relations = self.context.get(
            "node_file_relations",
            PrefetchedNodeFileRelations(),
        )
        return {
            "id": instance.node_id,
            "type": instance.node_type,
            "position": {"x": instance.position_x, "y": instance.position_y},
            "data": instance.serialize_data(node_file_relations),
            "selected": instance.selected,
            "dragging": instance.dragging,
            "draggable": instance.draggable,
            "selectable": instance.selectable,
            "connectable": instance.connectable,
            "deletable": instance.deletable,
            "hidden": instance.hidden,
            "sourcePosition": instance.source_position or None,
            "targetPosition": instance.target_position or None,
            "parentId": instance.parent_id or None,
            "zIndex": instance.z_index,
            "dragHandle": instance.drag_handle or None,
            "width": instance.width,
            "height": instance.height,
            "style": instance.style,
            "className": instance.class_name or None,
        }

    def create(self, validated_data):
        # Handle creation with typed data based on node_type
        node_type = validated_data["node_type"]
        data_dict = validated_data.pop("data", {})

        # Create appropriate data object based on type
        data_serializer_map = {
            NodeType.STEP: StepNodeDataSerializer,
            NodeType.START: StartNodeDataSerializer,
            NodeType.CHAT_OUTPUT: ChatOutputNodeDataSerializer,
            NodeType.STRUCTURED_OUTPUT: StructuredOutputNodeDataSerializer,
            NodeType.NOTES: NotesNodeDataSerializer,
            NodeType.FILE: FileNodeDataSerializer,
        }

        serializer_class = data_serializer_map.get(node_type)

        if serializer_class:
            # Convert camelCase keys to snake_case (frontend sends camelCase)
            snake_case_data = underscoreize(data_dict or {})

            # Filter incoming data to only allowed fields for the target serializer
            allowed_fields = set(getattr(serializer_class.Meta, "fields", []))
            filtered_data = {
                k: v for k, v in snake_case_data.items() if k in allowed_fields
            }

            data_serializer = serializer_class(
                data=filtered_data,
                context={"owner": validated_data["workflow"].user},
            )
            if data_serializer.is_valid(raise_exception=True):
                data_object = data_serializer.save()

                # Set content type for generic foreign key
                validated_data["data_content_type"] = ContentType.objects.get_for_model(
                    data_object
                )
                validated_data["data_object_id"] = data_object.id

        return WorkflowNode.objects.create(**validated_data)

    def update(self, instance, validated_data):
        # Update typed data if provided
        data_dict = validated_data.pop("data", None)

        if data_dict and instance.data_object:
            # Update appropriate data object based on type
            data_serializer_map = {
                NodeType.STEP: StepNodeDataSerializer,
                NodeType.START: StartNodeDataSerializer,
                NodeType.CHAT_OUTPUT: ChatOutputNodeDataSerializer,
                NodeType.STRUCTURED_OUTPUT: StructuredOutputNodeDataSerializer,
                NodeType.NOTES: NotesNodeDataSerializer,
                NodeType.FILE: FileNodeDataSerializer,
            }
            serializer_class = data_serializer_map.get(instance.node_type)

            if serializer_class:
                # Convert camelCase keys to snake_case (frontend sends camelCase)
                snake_case_data = underscoreize(data_dict)

                # Filter incoming data to only allowed fields for the target serializer
                allowed_fields = set(serializer_class.Meta.fields)
                filtered_data = {
                    k: v for k, v in snake_case_data.items() if k in allowed_fields
                }

                # Update the existing data object
                data_serializer = serializer_class(
                    instance.data_object,
                    data=filtered_data,
                    partial=True,
                    context={"owner": instance.workflow.user},
                )
                if data_serializer.is_valid(raise_exception=True):
                    data_serializer.save()

        # Update simple fields on node instance
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


# ==========================================
# V2 API SERIALIZERS (GRAPH-BASED)
# ==========================================


class WorkflowRunV2Serializer(serializers.ModelSerializer):
    """
    V2 serializer for WorkflowRun with graph-based nodeStates.

    Key Differences from V1:
    - Uses `nodeStates` (dict) instead of `steps` (list)
    - Direct O(1) node access by node_id
    - All nodes in workflow included (execution + display)
    - Validation context normalized across node types
    - Consistent data shape across all endpoints
    - NEW: Flat `pendingValidation` for frontend - no extraction needed

    Response Structure:
        {
            "id": int,
            "workflow": int,
            "user": int,
            "started_at": datetime,
            "ended_at": datetime | null,
            "status": str,
            "nodeStates": {...},
            "pendingValidation": {
                "nodeId": str,
                "routes": [{"name": str, "description": str}, ...],
                "aiRecommendation": str | null,
                "context": {"aiAnalysis": str | null}
            } | null,
            "workflow_title": str,
            "workflow_description": str,
            "is_partial": bool
        }
    """

    nodeStates = serializers.SerializerMethodField()
    pendingValidation = serializers.SerializerMethodField()
    started_at = serializers.DateTimeField()
    status = serializers.CharField()
    workflow_title = serializers.SerializerMethodField()
    workflow_description = serializers.SerializerMethodField()
    is_partial = serializers.BooleanField(read_only=True)

    class Meta:
        model = WorkflowRun
        fields = [
            "id",
            "workflow",
            "user",
            "started_at",
            "ended_at",
            "status",
            "nodeStates",
            "pendingValidation",
            "workflow_title",
            "workflow_description",
            "is_partial",
        ]
        read_only_fields = [
            "id",
            "started_at",
            "ended_at",
            "status",
            "nodeStates",
            "pendingValidation",
            "workflow_title",
            "workflow_description",
            "is_partial",
        ]

    def get_nodeStates(self, obj):
        """
        Build graph-based execution state map using NodeExecutionStateBuilder.

        This is where the magic happens - transforms list-based WorkflowRunStep
        data into a graph-based map keyed by node_id.

        Performance:
            - 3 database queries total (with prefetching)
            - Cached at serializer level
            - O(1) access for frontend
        """
        builder = NodeExecutionStateBuilder()
        return builder.build_state(obj)

    def get_pendingValidation(self, obj):
        """
        Get flat pending validation data for frontend.

        Returns the first pending validation as a flat object matching
        frontend's PendingValidation type. Returns null if no pending validation.

        Response Format:
            {
                "nodeId": str,
                "routes": [{"name": str, "description": str}, ...],
                "aiRecommendation": str | null,
                "context": {"aiAnalysis": str | null}
            } | null
        """
        # Find the first step waiting for human validation
        pending_step = (
            obj.steps.filter(status=WorkflowRunStepStatus.PENDING_HUMAN_INPUT)
            .select_related("step_node")
            .first()
        )

        if not pending_step:
            return None

        step_data = (
            pending_step.step_node.data_object if pending_step.step_node else None
        )
        metadata = pending_step.metadata or {}

        # Handle StructuredOutputNodeData (routing node)
        if step_data and isinstance(step_data, StructuredOutputNodeData):
            routes = step_data.get_routes()
            ai_recommendation = metadata.get("ai_recommendation")
            ai_analysis = metadata.get("explanation") or metadata.get(
                MetadataKey.ANALYSIS
            )

            return {
                "nodeId": pending_step.step_node.node_id,
                "routes": routes,
                "aiRecommendation": ai_recommendation,
                "context": {"aiAnalysis": ai_analysis},
            }

        # Fallback for other node types that might need validation
        return {
            "nodeId": (
                pending_step.step_node.node_id if pending_step.step_node else None
            ),
            "routes": [],
            "aiRecommendation": None,
            "context": {"aiAnalysis": None},
        }

    def get_workflow_title(self, obj):
        """Get workflow title from related workflow."""
        return _get_workflow_title(obj)

    def get_workflow_description(self, obj):
        """Get workflow description from related workflow."""
        return _get_workflow_description(obj)
