"""
ViewSets for MCP API.
"""

import json
import logging
import time

from rest_framework import viewsets, status
from rest_framework import mixins
from rest_framework.decorators import api_view, permission_classes
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.permissions import AllowAny, IsAuthenticated
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from asgiref.sync import async_to_sync

from common.permissions import IsResearcherOrAbove, IsSupervisorOrAbove
from mcp.services.mcp_gateway import (
    TOOLS_CHANGED,
    announce_change,
    handle_jsonrpc,
    mark_listed,
    open_session,
    session_known,
)
from mcp.constants import MCPAuthType, MCPServerReview
from mcp.models import MCPServer, UserMCPConnection, MCPToolExecution
from mcp.api.ask_dare import SERVICE_CALLS, SERVICES
from mcp.api.serializers import (
    MCPServerCreateSerializer,
    MCPServerReviewSerializer,
    MCPServerSerializer,
    UserMCPConnectionSerializer,
    UserMCPConnectionCreateSerializer,
    MCPToolExecutionSerializer,
    ToolCallSerializer,
    ToolDefinitionSerializer,
    ConnectionTestResultSerializer,
    OAuthStartSerializer,
)
from mcp.services.connection_news import connection_changed
from mcp.services.credential_service import MCPCredentialService
from mcp.services.mcp_manager import mcp_manager, MCPManagerError
from mcp.services.oauth_service import mcp_oauth_service, MCPOAuthError
from mcp.services.server_access import (reviews_servers, user_connections,
                                        visible_servers)
from research.api.permissions import IsResearchFeatureEnabled
from research.models import ResearchProject
from research.services.tool_readiness import mark_tools_connected

logger = logging.getLogger(__name__)


class MCPServerViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """
    ViewSet for listing available MCP servers.
    
    Endpoints:
    - GET /mcp/api/servers/ - List all active servers
    - GET /mcp/api/servers/{slug}/ - Get server details
    - GET /mcp/api/servers/{slug}/tools/ - Get tools for a server (requires connection)
    - POST /mcp/api/servers/{slug}/approve/ - Show a pending server to everyone (reviewers)
    """
    serializer_class = MCPServerSerializer
    permission_classes = [IsAuthenticated]
    ask_dare = SERVICES
    lookup_field = 'slug'

    def get_permissions(self):
        if self.action == 'create':
            return [IsResearcherOrAbove()]
        if self.action == 'approve':
            return [IsSupervisorOrAbove()]
        return [permission() for permission in self.permission_classes]

    def get_serializer_class(self):
        if self.action == 'create':
            return MCPServerCreateSerializer
        if reviews_servers(self.request.user):
            return MCPServerReviewSerializer
        return MCPServerSerializer

    def get_queryset(self):
        return visible_servers(self.request.user).select_related('created_by')

    def perform_create(self, serializer):
        user = self.request.user
        serializer.save(
            created_by=user,
            review_status=(
                MCPServerReview.APPROVED
                if reviews_servers(user)
                else MCPServerReview.PENDING
            ),
        )

    @action(detail=True, methods=['post'], url_path='approve')
    def approve(self, request, slug=None):
        server = self.get_object()
        server.review_status = MCPServerReview.APPROVED
        server.save(update_fields=['review_status', 'updated_at'])
        return Response(self.get_serializer(server).data)

    @action(detail=True, methods=['get'], url_path='tools')
    def tools(self, request, slug=None):
        """
        Get available tools for an MCP server.
        
        Requires the user to have an active connection to this server.
        Tools are cached in Redis to avoid repeated subprocess spawns.
        """
        server = self.get_object()

        # Check user has a connection
        connection = user_connections(request.user).filter(server=server).first()

        if not connection or not _connection_has_auth(connection):
            return Response(
                {'error': 'No active connection to this server. Please connect first.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            # Decrypt credentials
            credentials = _get_connection_credentials(connection)

            # Get tools (cached in Redis)
            tools = async_to_sync(mcp_manager.get_available_tools)(server, credentials)

            # Also update DB cache as fallback
            connection.cached_tools = tools

            connection.tools_cached_at = timezone.now()
            connection.save(update_fields=['cached_tools', 'tools_cached_at'])

            serializer = ToolDefinitionSerializer(tools, many=True)
            return Response({
                'tools': serializer.data,
                'count': len(tools),
                'cached': True  # Could be enhanced to indicate cache hit/miss
            })

        except MCPManagerError as e:
            return Response(
                {'error': str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        except Exception as e:
            return Response(
                {'error': f'Failed to get tools: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['post'], url_path='oauth/start')
    def oauth_start(self, request, slug=None):
        """Start OAuth for a remote MCP server and return the provider URL."""
        server = self.get_object()
        if server.auth_type != MCPAuthType.OAUTH2:
            return Response(
                {'error': f'{server.name} does not use OAuth.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            oauth_start = mcp_oauth_service.build_authorization_url(
                server=server,
                user_id=request.user.id,
                request=request,
            )
        except MCPOAuthError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        serializer = OAuthStartSerializer({
            'authorization_url': oauth_start.authorization_url,
            'state': oauth_start.state,
        })
        return Response(serializer.data)


class UserMCPConnectionViewSet(viewsets.ModelViewSet):
    """
    ViewSet for managing user's MCP connections.
    
    Endpoints:
    - GET /mcp/api/connections/ - List user's connections
    - POST /mcp/api/connections/ - Create/update connection with credentials
    - GET /mcp/api/connections/{server_slug}/ - Get connection details
    - DELETE /mcp/api/connections/{server_slug}/ - Disconnect from server
    - POST /mcp/api/connections/{server_slug}/test/ - Test connection
    - POST /mcp/api/connections/{server_slug}/execute/ - Execute a tool
    """
    permission_classes = [IsAuthenticated]
    lookup_field = 'server__slug'
    lookup_url_kwarg = 'server_slug'

    def get_queryset(self):
        return user_connections(self.request.user)

    def get_serializer_class(self):
        if self.action == 'create':
            return UserMCPConnectionCreateSerializer
        return UserMCPConnectionSerializer

    def create(self, request, *args, **kwargs):
        """Create or update an MCP connection with credentials."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        connection = serializer.save()

        response_serializer = UserMCPConnectionSerializer(connection)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        """Disconnect from an MCP server (soft delete)."""
        connection = self.get_object()
        connection.is_active = False
        connection.encrypted_credentials = {}
        connection.save(update_fields=['is_active', 'encrypted_credentials', 'updated_at'])
        connection_changed(connection)

        return Response(
            {'message': f'Disconnected from {connection.server.name}'},
            status=status.HTTP_200_OK
        )

    @action(detail=True, methods=['post'], url_path='test')
    def test_connection(self, request, server_slug=None):
        """Test that the connection credentials work."""
        connection = self.get_object()

        if not _connection_has_auth(connection):
            return Response(
                {'success': False, 'message': 'No credentials configured'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            credentials = _get_connection_credentials(connection)

            success, message = async_to_sync(mcp_manager.test_connection)(
                connection.server,
                credentials
            )

            serializer = ConnectionTestResultSerializer({
                'success': success,
                'message': message
            })
            return Response(serializer.data)

        except Exception as e:
            return Response({
                'success': False,
                'message': f'Test failed: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['post'], url_path='execute')
    def execute_tool(self, request, server_slug=None):
        """
        Execute a tool on this MCP server.
        
        Request body:
        {
            "tool_name": "send_message",
            "arguments": {"channel": "C123", "text": "Hello"}
        }
        """
        connection = self.get_object()

        if not _connection_has_auth(connection):
            return Response(
                {'error': 'No credentials configured'},
                status=status.HTTP_400_BAD_REQUEST
            )

        serializer = ToolCallSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        tool_name = serializer.validated_data['tool_name']
        arguments = serializer.validated_data['arguments']

        try:
            credentials = _get_connection_credentials(connection)

            result = async_to_sync(mcp_manager.call_tool)(
                user=request.user,
                server=connection.server,
                tool_name=tool_name,
                arguments=arguments,
                credentials=credentials
            )

            return Response({
                'success': True,
                'result': result
            })

        except MCPManagerError as e:
            return Response({
                'success': False,
                'error': str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            return Response({
                'success': False,
                'error': f'Execution failed: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class MCPToolExecutionViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Read-only ViewSet for tool execution history.
    
    Endpoints:
    - GET /mcp/api/executions/ - List user's tool executions
    - GET /mcp/api/executions/{id}/ - Get execution details
    """
    serializer_class = MCPToolExecutionSerializer
    permission_classes = [IsAuthenticated]
    ask_dare = SERVICE_CALLS

    def get_queryset(self):
        queryset = MCPToolExecution.active_objects.filter(
            user=self.request.user
        ).select_related('server')

        # Optional filtering
        server_slug = self.request.query_params.get('server')
        if server_slug:
            queryset = queryset.filter(server__slug=server_slug)

        status_filter = self.request.query_params.get('status')
        if status_filter:
            queryset = queryset.filter(status=status_filter)

        return queryset


@api_view(['GET'])
@permission_classes([AllowAny])
def oauth_callback(request):
    """Complete remote MCP OAuth and redirect the user back to the MCP page."""
    code = request.query_params.get('code')
    state = request.query_params.get('state')
    error = request.query_params.get('error')

    if error:
        return _oauth_callback_response("", "error", error)
    if not code or not state:
        return _oauth_callback_response("", "error", "Missing OAuth code or state")

    try:
        state_data = mcp_oauth_service.pop_state(state)
        user = get_user_model().objects.get(id=state_data["user_id"])
        server = visible_servers(user).get(slug=state_data["server_slug"])
        token = async_to_sync(mcp_oauth_service.exchange_code)(
            server=server,
            code=code,
            code_verifier=state_data["code_verifier"],
            request=request,
        )

        connection, _ = UserMCPConnection.all_objects.get_or_create(
            user=user,
            server=server,
        )
        connection.encrypted_credentials = MCPCredentialService.encrypt_credentials(
            token.to_credentials()
        )
        connection.auth_metadata = token.to_metadata()
        connection.is_active = True
        connection.is_deleted = False
        connection.save(update_fields=[
            'encrypted_credentials',
            'auth_metadata',
            'is_active',
            'is_deleted',
            'updated_at',
        ])
        connection_changed(connection)
    except (MCPServer.DoesNotExist, get_user_model().DoesNotExist):
        return _oauth_callback_response("", "error", "OAuth connection target no longer exists")
    except MCPOAuthError as e:
        return _oauth_callback_response("", "error", str(e))
    except Exception as e:
        return _oauth_callback_response("", "error", f"OAuth callback failed: {str(e)}")

    return _oauth_callback_response(server.slug, "success", f"Connected {server.name}")


def _oauth_callback_response(server_slug: str, status_value: str, message: str):
    redirect_url = mcp_oauth_service.get_frontend_redirect_url(
        server_slug=server_slug,
        status=status_value,
        message=message,
    )
    if redirect_url:
        return redirect(redirect_url)
    return Response({
        'server': server_slug,
        'status': status_value,
        'message': message,
    })


def _connection_has_auth(connection: UserMCPConnection) -> bool:
    if connection.server.auth_type == MCPAuthType.NONE:
        return True
    return bool(connection.encrypted_credentials)


def _get_connection_credentials(connection: UserMCPConnection) -> dict:
    credentials = MCPCredentialService.decrypt_credentials(
        connection.encrypted_credentials
    )
    if connection.server.auth_type != MCPAuthType.OAUTH2:
        return credentials

    expires_at = connection.auth_metadata.get("expires_at")
    refresh_token = MCPCredentialService.get_refresh_token(credentials)
    if not expires_at or not refresh_token or expires_at > int(time.time()) + 60:
        return credentials

    token = async_to_sync(mcp_oauth_service.refresh_access_token)(
        connection.server,
        refresh_token,
    )
    connection.encrypted_credentials = MCPCredentialService.encrypt_credentials(
        token.to_credentials()
    )
    connection.auth_metadata = token.to_metadata()
    connection.save(update_fields=[
        'encrypted_credentials',
        'auth_metadata',
        'updated_at',
    ])
    return token.to_credentials()


class MCPGatewayView(APIView):
    """
    MCP Streamable HTTP gateway for a research agent (Hermes): DARE's tools
    plus the caller's connected tools for the project named in
    ``X-DARE-Project``. Plain JSON in and out, so the JSON-RPC envelope and
    tool arguments stay verbatim.

    POST /mcp/api/gateway/  — one MCP JSON-RPC message.
    """

    permission_classes = [
        IsAuthenticated,
        IsResearcherOrAbove,
        IsResearchFeatureEnabled,
    ]
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def post(self, request):
        payload = request.data if isinstance(request.data, dict) else {}
        project = ResearchProject.active_objects.filter(
            id=request.headers.get("X-DARE-Project") or None, user=request.user
        ).first()
        method = payload.get("method")
        session_id = request.headers.get("Mcp-Session-Id", "")
        if session_id and method != "initialize" and not session_known(session_id):
            # Unknown or expired session: per MCP, a 404 makes the client start a new one.
            return HttpResponse(status=404)
        run_key = request.headers.get("X-DARE-Run-Session", "")
        response = handle_jsonrpc(request.user, payload, run_key, project)
        if method == "initialize":
            reply = Response(response)
            reply["Mcp-Session-Id"] = open_session()
            return reply
        if project is not None:
            mark_tools_connected(project.id)
        if method == "tools/list" and session_id:
            mark_listed(session_id, request.user, project)
        elif (
            response is not None
            and session_id
            and announce_change(session_id, request.user, project)
        ):
            # Announce the change ahead of this reply; the client lists again.
            return _event_stream([TOOLS_CHANGED, response])
        if response is None:  # notification — no body
            return HttpResponse(status=202)
        return Response(response)


def _event_stream(messages):
    body = "".join(
        f"event: message\ndata: {json.dumps(m)}\n\n" for m in messages if m is not None
    )
    return HttpResponse(body, content_type="text/event-stream")


class QuillmarkQuillsView(APIView):
    """
    List document templates ("quills") from the quillmark MCP server.

    Feeds the chat composer's Documents picker: name, version, and an
    LLM/user-facing description per quill. This is an optional UI convenience;
    model tool discovery still comes from the selected MCP server itself.

    GET /mcp/api/quillmark/quills/
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        server = MCPServer.active_objects.filter(slug="quillmark").first()
        if not server or not server.remote_url:
            return Response({"quills": []})

        connection = user_connections(request.user).filter(server=server).first()
        if not connection or not _connection_has_auth(connection):
            return Response(
                {"error": "Connect the Quillmark MCP server first."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            credentials = _get_connection_credentials(connection)
            result = async_to_sync(mcp_manager.call_tool)(
                user=request.user,
                server=server,
                tool_name="list_quills",
                arguments={},
                credentials=credentials,
            )
            quills = self._extract_quills(result)
        except Exception as e:
            logger.warning("[QuillmarkQuills] list_quills failed: %s", e)
            return Response(
                {"error": "The Quillmark template catalog is unavailable."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response({"quills": quills})

    @staticmethod
    def _extract_quills(result):
        structured = result.get("structuredContent") or {}
        quills = structured.get("quills")
        if quills is None:
            content = result.get("content") or []
            text_block = next(
                (
                    block
                    for block in content
                    if isinstance(block, dict) and isinstance(block.get("text"), str)
                ),
                {},
            )
            quills = json.loads(text_block.get("text", "{}")).get("quills", [])
        return quills if isinstance(quills, list) else []
