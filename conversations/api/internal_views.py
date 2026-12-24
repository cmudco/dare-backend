"""
Internal API views for service-to-service communication (SocraticBots <-> DARE).

These views use X-Internal-Key authentication for trusted backend-to-backend calls
where JWT authentication is not appropriate (e.g., viewing student data on behalf of professors).
"""

import logging

from django.db.models import Count
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import HasInternalKey
from conversations.constants import ConversationSource
from conversations.models import Conversation, Message
from conversations.services.llm_filter_service import bot_model_problem
from users.models import User

logger = logging.getLogger(__name__)


class BotQuerySerializer(serializers.Serializer):
    bot_id = serializers.IntegerField()


class AnonymousConversationsView(APIView):
    """The visitor chats of a public bot, for the people who manage it.

    Socratic Bots checks who is asking. The visitor's session id opens the chat,
    so it is never part of the answer.
    """

    authentication_classes = []
    permission_classes = [HasInternalKey]

    def get(self, request):
        query = BotQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        chats = (
            Conversation.active_objects.filter(
                bot_id=query.validated_data["bot_id"],
                source=ConversationSource.SOCRATIC_BOTS,
                user__isnull=True,
                anonymous_session_id__isnull=False,
            )
            .annotate(message_count=Count("messages"))
            .order_by("-created_at")
        )
        conversations = [
            {
                "conversation_id": chat.conversation_id,
                "title": chat.title or f"Visitor chat {chat.conversation_id[:8]}",
                "created_at": chat.created_at.isoformat(),
                "message_count": chat.message_count,
                "bot_id": chat.bot_id,
            }
            for chat in chats
        ]
        return Response(
            {"conversations": conversations, "total_count": len(conversations)}
        )


class InternalUserConversationsView(APIView):
    """
    Internal service endpoint to fetch conversations for a specific user.

    Used by SocraticBots backend to display student conversations in Bot Access Management.
    Authenticates via X-Internal-Key header (service-to-service communication).

    Query params:
        user_id (required): DARE user ID to fetch conversations for
        bot_id (optional): Filter by specific bot ID

    Returns:
        List of conversations with id, title, createdAt, messageCount, botId
    """
    authentication_classes = []
    permission_classes = [HasInternalKey]

    def get(self, request):
        # Get required user_id param
        user_id = request.query_params.get('user_id')
        if not user_id:
            return Response(
                {'error': 'user_id query parameter is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            user_id = int(user_id)
        except ValueError:
            return Response(
                {'error': 'user_id must be an integer'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Build queryset for SocraticBots conversations
        queryset = Conversation.active_objects.filter(
            user_id=user_id,
            source='SocraticBots'
        ).select_related('user').order_by('-created_at')

        # Optional bot_id filter
        bot_id = request.query_params.get('bot_id')
        if bot_id:
            try:
                bot_id = int(bot_id)
                queryset = queryset.filter(bot_id=bot_id)
            except ValueError:
                return Response(
                    {'error': 'bot_id must be an integer'},
                    status=status.HTTP_400_BAD_REQUEST
                )

        # Build response data
        conversations = []
        for conv in queryset:
            conversations.append({
                'conversation_id': conv.conversation_id,
                'title': conv.title,
                'created_at': conv.created_at.isoformat(),
                'message_count': Message.active_objects.filter(conversation=conv).count(),
                'bot_id': conv.bot_id,
            })

        return Response({
            'conversations': conversations,
            'total_count': len(conversations),
        })


class InternalConversationMessagesView(APIView):
    """
    Internal API endpoint to fetch messages for one of a bot's conversations.
    Used by SocraticBots backend for professor read-only view of student conversations.

    Authentication: X-Internal-Key header (service-to-service)

    Args:
        conversation_id: DARE conversation ID (path parameter)

    Query params:
        bot_id (required): Bot the professor manages; other bots' chats are 404

    Returns:
        List of messages with role, content, createdAt
    """
    authentication_classes = []
    permission_classes = [HasInternalKey]

    def get(self, request, conversation_id):
        query = BotQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)

        # Get conversation
        try:
            conversation = Conversation.active_objects.get(
                conversation_id=conversation_id,
                source=ConversationSource.SOCRATIC_BOTS,
                bot_id=query.validated_data["bot_id"],
            )
        except Conversation.DoesNotExist:
            return Response(
                {'error': 'Conversation not found'},
                status=status.HTTP_404_NOT_FOUND
            )

        # Get messages
        messages = Message.active_objects.filter(
            conversation=conversation
        ).order_by('created_at')

        # SenderType: 1 = PLAYER (user), 2 = AI_ASSISTANT
        message_list = []
        for msg in messages:
            role = 'user' if msg.sender_type == 1 else 'assistant'
            message_list.append({
                'message_id': str(msg.id),
                'role': role,
                'content': msg.message,
                'created_at': msg.created_at.isoformat(),
            })

        return Response({
            'conversation_id': conversation.conversation_id,
            'title': conversation.title,
            'messages': message_list,
            'total_count': len(message_list),
        })


class BotModelCheckRequestSerializer(serializers.Serializer):
    owner_dare_user_id = serializers.IntegerField()
    chat_model_dare_id = serializers.CharField(required=False, allow_null=True)
    tracking_model_dare_id = serializers.CharField(required=False, allow_null=True)


class InternalBotModelCheckView(APIView):
    """Tell Socratic Bots whether a bot's owner may save these models on it.

    Called on bot save. The response carries one problem code per field, or
    ``null`` when that model is fine; Socratic Bots turns codes into messages.
    """

    authentication_classes = []
    permission_classes = [HasInternalKey]

    def post(self, request):
        command = BotModelCheckRequestSerializer(data=request.data)
        command.is_valid(raise_exception=True)
        data = command.validated_data
        owner = User.objects.filter(pk=data["owner_dare_user_id"]).first()
        if owner is None:
            return Response(
                {"error": "Owner not found"}, status=status.HTTP_404_NOT_FOUND
            )

        chat_ref = data.get("chat_model_dare_id")
        tracking_ref = data.get("tracking_model_dare_id")
        return Response(
            {
                "chat_model_problem": (
                    bot_model_problem(owner, chat_ref, is_tracking=False)
                    if chat_ref
                    else None
                ),
                "tracking_model_problem": (
                    bot_model_problem(owner, tracking_ref, is_tracking=True)
                    if tracking_ref
                    else None
                ),
            }
        )
