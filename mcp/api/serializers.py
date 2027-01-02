"""
Serializers for MCP API.
"""

from django.db.models import Q
from rest_framework import serializers
from core.helpers.public_http import is_public_url
from mcp.constants import MCPAuthType, MCPTransport
from mcp.models import MCPServer, UserMCPConnection, MCPToolExecution
from mcp.services.connection_news import connection_changed
from mcp.services.credential_service import MCPCredentialService
from mcp.services.server_access import visible_servers


class MCPServerSerializer(serializers.ModelSerializer):
    """
    Serializer for listing available MCP servers. ``created_by`` is null here: only
    reviewers see it, through ``MCPServerReviewSerializer``.
    """

    created_by = serializers.SerializerMethodField()

    class Meta:
        model = MCPServer
        fields = [
            'id',
            'name',
            'slug',
            'description',
            'icon',
            'transport',
            'auth_type',
            'remote_url',
            'oauth_authorize_url',
            'oauth_token_url',
            'oauth_registration_url',
            'required_credentials',
            'credentials_help_url',
            'setup_guide',
            'review_status',
            'created_by',
            'is_active',
            'created_at',
        ]
        read_only_fields = fields

    def get_created_by(self, server) -> None:
        return None


class MCPServerSubmitterSerializer(serializers.Serializer):
    """The person who added a server, as its reviewers see them."""

    name = serializers.CharField(source='get_full_name')
    email = serializers.EmailField()


class MCPServerReviewSerializer(MCPServerSerializer):
    """A server as its reviewers see it, with who added it."""

    created_by = MCPServerSubmitterSerializer(read_only=True)


class MCPServerSelectionField(serializers.PrimaryKeyRelatedField):
    """
    Servers selected on a saved record (``many=True``): any its owner may use, plus
    those already on it, since access can end after a server was selected. The owner
    is ``context["owner"]``, or else the requesting user. Running a server's tools
    checks access again.
    """

    def get_queryset(self):
        owner = self.context.get('owner') or self.context['request'].user
        allowed = Q(pk__in=visible_servers(owner))
        saved = self.parent.parent.instance
        if saved is not None:
            allowed |= Q(pk__in=getattr(saved, self.parent.source).values('pk'))
        return MCPServer.all_objects.filter(allowed)


class MCPServerCreateSerializer(serializers.ModelSerializer):
    """Staff-only serializer for adding hosted remote MCP servers."""

    class Meta:
        model = MCPServer
        fields = [
            'id',
            'name',
            'slug',
            'description',
            'icon',
            'transport',
            'auth_type',
            'remote_url',
            'remote_headers',
            'oauth_authorize_url',
            'oauth_token_url',
            'oauth_registration_url',
            'oauth_scope',
            'oauth_client_id',
            'required_credentials',
            'credentials_help_url',
            'setup_guide',
            'review_status',
            'is_active',
            'created_at',
        ]
        read_only_fields = ['id', 'review_status', 'created_at']

    # DARE itself calls these; the authorize URL only opens in the user's browser.
    SERVER_SIDE_URL_FIELDS = ('remote_url', 'oauth_token_url', 'oauth_registration_url')

    def validate(self, attrs):
        transport = attrs.get('transport', MCPTransport.STREAMABLE_HTTP)
        auth_type = attrs.get('auth_type', MCPAuthType.NONE)
        remote_url = attrs.get('remote_url', '')

        if transport != MCPTransport.STREAMABLE_HTTP:
            raise serializers.ValidationError({
                'transport': 'In-app MCP server creation only supports hosted Streamable HTTP MCP servers.'
            })

        if not remote_url:
            raise serializers.ValidationError({
                'remote_url': 'Remote MCP URL is required.'
            })

        if not remote_url.startswith('https://'):
            raise serializers.ValidationError({
                'remote_url': 'Remote MCP URL must use HTTPS.'
            })

        for field in self.SERVER_SIDE_URL_FIELDS:
            url = attrs.get(field)
            if url and not is_public_url(url):
                raise serializers.ValidationError({
                    field: 'This address must be reachable on the public internet.'
                })

        if auth_type == MCPAuthType.OAUTH2:
            registration_url = attrs.get('oauth_registration_url', '')
            client_id = attrs.get('oauth_client_id', '')
            authorize_url = attrs.get('oauth_authorize_url', '')
            token_url = attrs.get('oauth_token_url', '')

            if not registration_url and not client_id:
                raise serializers.ValidationError({
                    'oauth_registration_url': 'OAuth MCP servers need dynamic registration or a client ID.'
                })
            if client_id and (not authorize_url or not token_url):
                raise serializers.ValidationError({
                    'oauth_authorize_url': 'Static OAuth client configuration requires authorize and token URLs.'
                })

        return attrs

    def create(self, validated_data):
        validated_data['transport'] = MCPTransport.STREAMABLE_HTTP
        validated_data.setdefault('command', '')
        validated_data.setdefault('args', [])
        validated_data.setdefault('docker_image', '')
        validated_data.setdefault('remote_headers', {})
        validated_data.setdefault('required_credentials', [])
        return super().create(validated_data)


class UserMCPConnectionSerializer(serializers.ModelSerializer):
    """
    Serializer for user MCP connections.
    
    Returns masked credentials for security.
    """
    server = MCPServerSerializer(read_only=True)
    server_slug = serializers.SlugRelatedField(
        queryset=MCPServer.active_objects.none(),
        slug_field='slug',
        write_only=True,
        source='server'
    )
    masked_credentials = serializers.SerializerMethodField()
    has_credentials = serializers.SerializerMethodField()

    class Meta:
        model = UserMCPConnection
        fields = [
            'id',
            'server',
            'server_slug',
            'masked_credentials',
            'has_credentials',
            'auth_metadata',
            'is_active',
            'last_used_at',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id', 'server', 'masked_credentials', 'has_credentials',
            'auth_metadata', 'last_used_at', 'created_at', 'updated_at'
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only a request can write; without one this serializer only reads.
        if 'request' in self.context:
            self.fields['server_slug'].queryset = visible_servers(
                self.context['request'].user
            )

    def get_masked_credentials(self, obj):
        """Return masked version of stored credentials."""
        if not obj.encrypted_credentials:
            return {}
        
        # Decrypt then mask
        decrypted = MCPCredentialService.decrypt_credentials(obj.encrypted_credentials)
        return MCPCredentialService.mask_credentials(decrypted)

    def get_has_credentials(self, obj):
        """Check if credentials are set."""
        if obj.server.auth_type == MCPAuthType.NONE:
            return True
        return bool(obj.encrypted_credentials)


class UserMCPConnectionCreateSerializer(serializers.Serializer):
    """
    Serializer for creating/updating MCP connections with credentials.
    """
    server_slug = serializers.SlugRelatedField(
        queryset=MCPServer.active_objects.none(),
        slug_field='slug',
        source='server'
    )
    credentials = serializers.DictField(
        child=serializers.CharField(allow_blank=True),
        help_text="Credential key-value pairs"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['server_slug'].queryset = visible_servers(
            self.context['request'].user
        )

    def validate(self, attrs):
        """Validate required credentials are provided."""
        server = attrs['server']
        credentials = attrs['credentials']

        if server.auth_type == MCPAuthType.NONE:
            return attrs

        if server.auth_type == MCPAuthType.OAUTH2:
            raise serializers.ValidationError({
                'credentials': 'OAuth MCP servers must be connected through the OAuth flow.'
            })

        is_valid, missing = MCPCredentialService.validate_credentials_schema(
            credentials,
            server.required_credentials
        )

        if not is_valid:
            raise serializers.ValidationError({
                'credentials': f"Missing required credentials: {', '.join(missing)}"
            })

        return attrs

    def create(self, validated_data):
        """Create or update connection with encrypted credentials."""
        user = self.context['request'].user
        server = validated_data['server']
        credentials = validated_data['credentials']

        # Encrypt credentials
        encrypted = MCPCredentialService.encrypt_credentials(credentials)

        # Get or create connection
        connection, created = UserMCPConnection.all_objects.get_or_create(
            user=user,
            server=server,
            defaults={
                'encrypted_credentials': encrypted,
                'auth_metadata': {
                    "auth_type": server.auth_type,
                },
            }
        )

        if not created:
            connection.encrypted_credentials = encrypted
            connection.auth_metadata = {
                "auth_type": server.auth_type,
            }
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

        return connection


class OAuthStartSerializer(serializers.Serializer):
    """OAuth authorization URL returned for remote MCP login."""

    authorization_url = serializers.URLField()
    state = serializers.CharField()


class OAuthCompleteSerializer(serializers.Serializer):
    """What the provider's consent page answered."""

    code = serializers.CharField()
    state = serializers.CharField()


class MCPToolExecutionSerializer(serializers.ModelSerializer):
    """Serializer for tool execution history."""

    server_name = serializers.CharField(source='server.name', read_only=True)
    server_slug = serializers.CharField(source='server.slug', read_only=True)

    class Meta:
        model = MCPToolExecution
        fields = [
            'id',
            'server_name',
            'server_slug',
            'tool_name',
            'tool_arguments',
            'status',
            'result',
            'error_message',
            'execution_time_ms',
            'created_at',
        ]
        read_only_fields = fields


class ToolCallSerializer(serializers.Serializer):
    """Serializer for executing a tool call."""

    tool_name = serializers.CharField(max_length=255)
    arguments = serializers.DictField(default=dict)


class ToolDefinitionSerializer(serializers.Serializer):
    """Serializer for tool definitions returned by MCP servers."""

    name = serializers.CharField()
    description = serializers.CharField(allow_blank=True, required=False)
    inputSchema = serializers.DictField(required=False)


class ConnectionTestResultSerializer(serializers.Serializer):
    """Serializer for connection test results."""

    success = serializers.BooleanField()
    message = serializers.CharField()
