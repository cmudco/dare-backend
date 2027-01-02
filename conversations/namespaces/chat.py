"""
Chat Namespace for Socket.IO

Handles all real-time chat functionality including:
- User authentication via JWT (authenticated users)
- Session-based authentication (public/anonymous users)
- Conversation subscriptions (join/leave rooms)
- Message sending and streaming
- Learning progress (Socratic platform)

This namespace replaces the per-conversation ChatConsumer pattern
with a single persistent connection model.
"""

import json
import logging
import base64
from typing import Dict, Any, Optional, Set
from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from core.utils.db import db_reconnect_on_stale
import socketio
from django.utils.translation import gettext as _

from artifacts.services.reports import deliver_report
from billing.exceptions import PaymentRequiredError
from conversations.socket_server import sio
from conversations.models import Conversation
from conversations.constants import (
    ErrorCode,
    ErrorMessage,
    ConversationSource,
    DEFAULT_ANONYMOUS_USER_NAME,
)
from conversations.services.message_coordinator import MessageCoordinator
from conversations.services.message_validation_service import MessageValidationService
from conversations.api.socket_serializers import (
    ArtifactReportSerializer,
    ToolApprovalSerializer,
)
from conversations.services.tool_approval_service import (
    ToolApprovalClosed,
    answer_tool_approvals,
)
from conversations.services.visitor_turn import visitor_turn
from conversations.namespaces.utils import detect_platform_from_socketio_environ
from users.models import User
from users.sso import user_for_access_token
from core.services.conversation_service import ConversationService
from core.services.whisper_service import WhisperService

logger = logging.getLogger(__name__)


class ChatNamespace(socketio.AsyncNamespace):
    """
    Socket.IO namespace for chat functionality.

    Key features:
    - Single connection per user (not per conversation)
    - Event-based room subscriptions
    - Built-in heartbeat via Socket.IO engine
    - Automatic reconnection support
    - Dual authentication: JWT (authenticated users) or session_id (public bots)
    """

    def __init__(self):
        super().__init__(namespace='/chat')
        self.conversation_service = ConversationService()

        # Session tracking: {sid: {'user': User|None, 'subscriptions': set(), 'platform': str, 'is_public': bool, 'session_id': str|None}}
        self.sessions: Dict[str, Dict[str, Any]] = {}

        # Active message coordinators: {f"{sid}_{conv_id}": MessageCoordinator}
        self.coordinators: Dict[str, MessageCoordinator] = {}

    # ==================== Connection Lifecycle ====================

    async def trigger_event(self, event, *args):
        if event not in {'connect', 'disconnect'} and args:
            session = self.sessions.get(args[0])
            if session and session.get('user'):
                active = await sync_to_async(db_reconnect_on_stale)(
                    User.objects.filter(
                        pk=session['user'].pk, is_active=True, is_deleted=False
                    ).exists
                )
                if not active:
                    await sio.disconnect(args[0], namespace=self.namespace)
                    return {'error': 'Account inactive or unavailable'}
        return await super().trigger_event(event, *args)

    async def on_connect(self, sid: str, environ: dict, auth: Optional[dict] = None):
        """
        Handle new connection with JWT or session_id authentication.

        Supports two authentication modes:
        1. JWT Token (authenticated users): auth={'token': 'jwt_token'}
        2. Session ID (public bots): auth={'sessionId': 'uuid', 'conversationId': 'uuid'}

        Args:
            sid: Socket session ID
            environ: ASGI environ dict with request info
            auth: Client-provided auth data

        Returns:
            True if auth successful, raises ConnectionRefusedError otherwise
        """
        try:
            if not auth:
                logger.warning(f"Socket.IO connect rejected: no auth provided (sid={sid})")
                raise socketio.exceptions.ConnectionRefusedError('Authentication required')

            # Check which auth mode is being used
            token = auth.get('token')
            session_id = auth.get('sessionId')

            if token:
                # JWT authentication for authenticated users
                return await self._connect_with_jwt(sid, environ, token)
            elif session_id:
                # Session-based authentication for public bots
                conversation_id = auth.get('conversationId')
                if not conversation_id:
                    raise socketio.exceptions.ConnectionRefusedError('conversationId required for session auth')
                return await self._connect_with_session(sid, session_id, conversation_id)
            else:
                logger.warning(f"Socket.IO connect rejected: no token or sessionId provided (sid={sid})")
                raise socketio.exceptions.ConnectionRefusedError('Authentication required: provide token or sessionId')

        except socketio.exceptions.ConnectionRefusedError:
            raise
        except Exception as e:
            logger.exception(f"Socket.IO connect error: {str(e)}")
            raise socketio.exceptions.ConnectionRefusedError(f'Connection failed: {str(e)}')

    async def _connect_with_jwt(self, sid: str, environ: dict, token: str) -> bool:
        """Handle JWT-based authentication for authenticated users."""
        user = await self._get_user(token)
        if not user or not user.is_active or user.is_deleted:
            raise socketio.exceptions.ConnectionRefusedError('Invalid or expired token')

        # Detect platform from Origin/Referer headers
        platform = detect_platform_from_socketio_environ(environ)

        # Store session data
        self.sessions[sid] = {
            'user': user,
            'subscriptions': set(),
            'platform': platform,
            'is_public': False,
            'session_id': None,
        }

        # Join user-specific room for direct notifications
        await sio.enter_room(sid, f'user_{user.id}', namespace='/chat')

        logger.info(f"Socket.IO connected (JWT): user={user.id}, sid={sid}, platform={platform}")
        return True

    async def _connect_with_session(self, sid: str, session_id: str, conversation_id: str) -> bool:
        """Handle session-based authentication for public bots."""
        # Get conversation and validate it belongs to this session
        conversation = await self.conversation_service.get_conversation_by_id(conversation_id)

        if not conversation:
            logger.warning(f"Invalid conversation_id for public bot: {conversation_id}")
            raise socketio.exceptions.ConnectionRefusedError('Invalid conversation')

        # Verify this conversation belongs to this anonymous session
        if conversation.anonymous_session_id != session_id:
            logger.warning(f"Session mismatch for conversation {conversation_id}")
            raise socketio.exceptions.ConnectionRefusedError('Invalid session for this conversation')

        # Only a bot's visitor chat is public
        if conversation.user is not None or conversation.bot_id is None:
            logger.warning(f"Conversation {conversation_id} is not a public conversation")
            raise socketio.exceptions.ConnectionRefusedError('Not a public conversation')

        # Only a public bot has signed-out chats, whatever Origin the visitor sends.
        platform = ConversationSource.SOCRATIC_BOTS.value

        # Store session data (user=None for public bots)
        self.sessions[sid] = {
            'user': None,
            'subscriptions': set(),
            'platform': platform,
            'is_public': True,
            'session_id': session_id,
            'conversation_id': conversation_id,  # Store for auto-subscribe
        }

        # Auto-subscribe to the conversation room (public bots connect directly to a conversation)
        room_name = f'conversation_{conversation_id}'
        await sio.enter_room(sid, room_name, namespace='/chat')
        self.sessions[sid]['subscriptions'].add(conversation_id)

        # Create coordinator for this conversation
        coordinator = MessageCoordinator(
            conversation=conversation,
            user=None,  # No user for public bots
            platform=platform,
            send_callback=self._create_send_callback(sid, conversation_id),
        )
        self.coordinators[f"{sid}_{conversation_id}"] = coordinator

        # Send conversation history
        await coordinator.send_conversation_history()
        await coordinator.sync_generations()

        # Send latest learning progress if applicable
        await coordinator.send_latest_learning_progress()

        logger.info(f"Socket.IO connected (session): conv_id={conversation_id}, sid={sid}, platform={platform}, bot_id={conversation.bot_id}")
        return True
    
    async def on_disconnect(self, sid: str, reason: Optional[str] = None):
        """
        Handle disconnection - cleanup session.

        Args:
            sid: Socket session ID
            reason: Engine.IO disconnect reason, when provided.
        """
        try:
            session = self.sessions.pop(sid, None)
            if not session:
                return

            user = session.get('user')
            subscriptions = session.get('subscriptions', ())
            is_public = session.get('is_public', False)

            if is_public:
                logger.info(
                    f"Socket.IO disconnected (public): session_id={session.get('session_id')}, "
                    f"sid={sid}, reason={reason or 'unknown'}"
                )
            else:
                logger.info(
                    f"Socket.IO disconnected (JWT): user={user.id if user else 'None'}, "
                    f"sid={sid}, reason={reason or 'unknown'}"
                )

            # Coordinator cleanup is local and must not depend on database I/O.
            for conv_id in subscriptions:
                self.coordinators.pop(f"{sid}_{conv_id}", None)

        except Exception as e:
            logger.exception(f"Socket.IO disconnect error: {str(e)}")
    
    # ==================== Subscription Events ====================
    
    async def on_subscribe_conversation(self, sid: str, data: dict) -> dict:
        """
        Subscribe to a conversation room to receive updates.

        Note: Public bot sessions are auto-subscribed on connect, so this is
        primarily for authenticated users switching between conversations.

        Args:
            sid: Socket session ID
            data: {'conversationId': 'uuid'}

        Returns:
            {'success': True, 'conversationId': 'uuid'} or {'error': 'message'}
        """
        try:
            session = self.sessions.get(sid)
            if not session:
                return {'error': 'Not authenticated'}

            # Public bots are auto-subscribed on connect
            if session.get('is_public', False):
                return {'success': True, 'conversationId': session.get('conversation_id')}

            conv_id = data.get('conversationId')
            if not conv_id:
                return {'error': 'Missing conversationId'}

            user = session['user']
            # Platform is determined at connection time via Origin header (single source of truth)
            platform = session.get('platform', 'DARE')

            # Validate user has access to this conversation
            conversation = await self.conversation_service.get_conversation(conv_id, user)
            if not conversation:
                return {'error': ErrorMessage.INVALID_CONVERSATION}

            # Join the conversation room
            room_name = f'conversation_{conv_id}'
            await sio.enter_room(sid, room_name, namespace='/chat')
            session['subscriptions'].add(conv_id)

            coordinator = MessageCoordinator(
                conversation=conversation,
                user=user,
                platform=platform,
                send_callback=self._create_send_callback(sid, conv_id),
            )
            self.coordinators[f"{sid}_{conv_id}"] = coordinator

            # Send conversation history
            await coordinator.send_conversation_history()
            await coordinator.sync_generations()

            # Send latest learning progress if applicable
            await coordinator.send_latest_learning_progress()

            logger.info(f"Subscribed to conversation: user={user.id}, conv_id={conv_id}")
            return {'success': True, 'conversationId': conv_id}

        except Exception as e:
            logger.exception(f"Subscribe error: {str(e)}")
            return {'error': str(e)}
    
    async def on_unsubscribe_conversation(self, sid: str, data: dict) -> dict:
        """
        Unsubscribe from a conversation room.
        
        Args:
            sid: Socket session ID
            data: {'conversationId': 'uuid'}
        
        Returns:
            {'success': True}
        """
        try:
            session = self.sessions.get(sid)
            if not session:
                return {'error': 'Not authenticated'}
            
            conv_id = data.get('conversationId')
            if conv_id not in session['subscriptions']:
                return {'success': True}  # Nothing to unsubscribe
            
            # Leave the room
            room_name = f'conversation_{conv_id}'
            await sio.leave_room(sid, room_name, namespace='/chat')
            session['subscriptions'].discard(conv_id)
            
            # A running turn outlives its coordinator here: it keeps streaming
            # to the room and is found again through the generation registry.
            self.coordinators.pop(f"{sid}_{conv_id}", None)

            logger.info(f"Unsubscribed from conversation: conv_id={conv_id}")
            return {'success': True}
            
        except Exception as e:
            logger.exception(f"Unsubscribe error: {str(e)}")
            return {'error': str(e)}
    
    # ==================== Message Events ====================

    @staticmethod
    async def _payload(coordinator: MessageCoordinator, data: dict) -> Dict[str, Any]:
        """What the sender may decide about the turn: for a visitor, only the words."""
        if coordinator.user is not None:
            return data
        return await database_sync_to_async(visitor_turn)(
            data, coordinator.conversation.bot_id
        )

    async def on_send_message(self, sid: str, data: dict) -> dict:
        """
        Handle new message in a conversation.

        Args:
            sid: Socket session ID
            data: Message payload with conversationId

        Returns:
            {'success': True} or {'error': 'message'}
        """
        try:
            session = self.sessions.get(sid)
            if not session:
                return {'error': 'Not authenticated'}

            conv_id = data.get('conversationId')
            if not conv_id or conv_id not in session['subscriptions']:
                return {'error': 'Not subscribed to this conversation'}

            # Get or create coordinator
            coordinator = self.coordinators.get(f"{sid}_{conv_id}")
            if not coordinator:
                return {'error': 'Conversation not initialized'}

            message_data = MessageValidationService.parse_new_message(
                await self._payload(coordinator, data)
            )

            # Determine sender name based on auth type
            user = session.get('user')
            is_public = session.get('is_public', False)
            sender_name = DEFAULT_ANONYMOUS_USER_NAME if is_public else user.email

            # Handle message (async, doesn't block return)
            await coordinator.handle_new_message(
                message_data=message_data,
                sender_name=sender_name,
            )

            return {'success': True}

        except Exception as e:
            logger.exception(f"Send message error: {str(e)}")
            return {'error': str(e)}

    async def on_send_voice_message(self, sid: str, data: dict) -> dict:
        """
        Handle voice message input - transcribe audio and send as text message.

        This is a thin wrapper that:
        1. Decodes base64 audio
        2. Transcribes it with WhisperService, which charges the sender
        3. Delegates to normal message flow

        Args:
            sid: Socket session ID
            data: {
                'conversationId': str,
                'audio': str (base64),
                'language': str (optional, default 'auto')
            }

        Returns:
            {'success': True} or {'error': 'message'}
        """
        try:
            session = self.sessions.get(sid)
            if not session:
                return {'error': 'Not authenticated'}

            conv_id = data.get('conversationId')
            if not conv_id or conv_id not in session['subscriptions']:
                return {'error': 'Not subscribed to this conversation'}

            # Get the coordinator
            coordinator = self.coordinators.get(f"{sid}_{conv_id}")
            if not coordinator:
                return {'error': 'Conversation not initialized'}

            if coordinator.user is None:
                return {'error': _('Sign in to use voice input.')}

            # Extract audio data
            audio_base64 = data.get('audio')
            language = data.get('language', 'auto')

            if not audio_base64:
                return {'error': 'Missing audio data'}

            # Send processing indicator
            await sio.emit('message', {
                'type': 'voice_processing',
                'status': 'transcribing',
            }, room=f'conversation_{conv_id}', namespace='/chat')

            # Transcribe audio

            try:
                audio_bytes = base64.b64decode(audio_base64)
            except Exception as e:
                logger.error(f"Failed to decode audio: {str(e)}")
                return {'error': 'Invalid audio data'}

            # Transcribe the audio bytes
            language_param = None if language == 'auto' else language
            whisper_service = await WhisperService.for_platform(coordinator.user)
            transcribed_text = await whisper_service.transcribe_bytes(
                audio_bytes, language_param
            )

            if not transcribed_text or not transcribed_text.strip():
                await sio.emit('message', {
                    'type': 'voice_transcription',
                    'status': 'error',
                    'error': 'Could not transcribe audio. Please try again.',
                }, room=f'conversation_{conv_id}', namespace='/chat')
                return {'error': 'Transcription returned empty result'}

            # Send transcription back to frontend (user can review/edit before sending)
            await sio.emit('message', {
                'type': 'voice_transcription',
                'status': 'complete',
                'text': transcribed_text.strip(),
            }, room=f'conversation_{conv_id}', namespace='/chat')

            logger.info(f"Voice transcribed: conv_id={conv_id}, chars={len(transcribed_text)}")
            return {'success': True, 'text': transcribed_text.strip()}

        except PaymentRequiredError as error:
            await sio.emit('message', {
                'type': 'voice_transcription',
                'status': 'error',
                'error': str(error),
            }, room=f'conversation_{conv_id}', namespace='/chat')
            return {'error': str(error)}

        except Exception as e:
            logger.exception(f"Send voice message error: {str(e)}")
            return {'error': str(e)}
    
    async def on_edit_message(self, sid: str, data: dict) -> dict:
        """
        Edit the latest user message and regenerate its answer.

        Args:
            sid: Socket session ID
            data: {'conversationId': 'uuid', 'message_id': 'id', 'message': 'new content', ...config}

        Returns:
            {'success': True} or {'error': 'message'}
        """
        try:
            session = self.sessions.get(sid)
            if not session:
                return {'error': 'Not authenticated'}

            conv_id = data.get('conversationId')
            if not conv_id or conv_id not in session['subscriptions']:
                return {'error': 'Not subscribed to this conversation'}

            coordinator = self.coordinators.get(f"{sid}_{conv_id}")
            if not coordinator:
                return {'error': 'Conversation not initialized'}

            message_data = MessageValidationService.validate_and_parse(
                await self._payload(coordinator, data)
            )

            await coordinator.handle_edit_message(message_data=message_data)
            return {'success': True}

        except Exception as e:
            logger.exception(f"Edit message error: {str(e)}")
            return {'error': str(e)}

    async def on_regenerate_response(self, sid: str, data: dict) -> dict:
        """
        Regenerate an AI response.
        
        Args:
            sid: Socket session ID
            data: {'conversationId': 'uuid', 'messageId': 'id', ...config}
        
        Returns:
            {'success': True} or {'error': 'message'}
        """
        try:
            session = self.sessions.get(sid)
            if not session:
                return {'error': 'Not authenticated'}
            
            conv_id = data.get('conversationId')
            if not conv_id or conv_id not in session['subscriptions']:
                return {'error': 'Not subscribed to this conversation'}
            
            coordinator = self.coordinators.get(f"{sid}_{conv_id}")
            if not coordinator:
                return {'error': 'Conversation not initialized'}
            
            # Validate message data
            message_data = MessageValidationService.validate_and_parse(
                await self._payload(coordinator, data)
            )
            
            await coordinator.handle_regenerate_response(message_data=message_data)
            return {'success': True}
            
        except Exception as e:
            logger.exception(f"Regenerate response error: {str(e)}")
            return {'error': str(e)}
    
    async def on_stop_generation(self, sid: str, data: dict) -> dict:
        """
        Stop the in-flight AI response for a conversation.

        The turn may run on another worker or under an earlier socket, so the
        request goes through the generation registry; the owning worker
        cancels it, which unwinds the provider stream and finalizes the
        partial message.

        Args:
            sid: Socket session ID
            data: {'conversationId': 'uuid', 'messageId': int (optional)}

        Returns:
            {'success': bool} or {'error': 'message'}
        """
        try:
            session = self.sessions.get(sid)
            if not session:
                return {'error': 'Not authenticated'}

            conv_id = data.get('conversationId')
            if not conv_id or conv_id not in session['subscriptions']:
                return {'error': 'Not subscribed to this conversation'}

            coordinator = self.coordinators.get(f"{sid}_{conv_id}")
            if not coordinator:
                return {'error': 'Conversation not initialized'}

            raw_message_id = data.get('messageId')
            try:
                message_id = int(raw_message_id) if raw_message_id is not None else None
            except (TypeError, ValueError):
                message_id = None

            requested = await coordinator.request_stop(message_id)
            logger.info(
                f"Stop generation: conv_id={conv_id}, message_id={message_id}, requested={requested}"
            )
            return {'success': requested}

        except Exception as e:
            logger.exception(f"Stop generation error: {str(e)}")
            return {'error': str(e)}

    async def on_respond_tool_approval(self, sid: str, data: dict) -> dict:
        """
        Answer the tool calls that are waiting for the user.

        The waiting turn may run on another worker, so each answer goes on its
        call's row, which the turn is reading.

        Args:
            sid: Socket session ID
            data: {'conversationId': 'uuid', 'messageId': int,
                'answers': [{'toolCallId': str,
                    'decision': ToolApprovalDecision value,
                    'arguments': dict the user changed (optional)}]}

        Returns:
            {'success': True} or {'error': 'message'}
        """
        session = self.sessions.get(sid)
        if not session or not session['user']:
            return {'error': 'Not authenticated'}

        serializer = ToolApprovalSerializer(data=data)
        if not serializer.is_valid():
            return {'error': 'Invalid tool approval'}
        answer = serializer.validated_data

        # Only the owner's own chat: a shared chat's readers cannot approve.
        conversation = await self.conversation_service.get_conversation(
            answer['conversationId'], session['user']
        )
        if conversation is None:
            return {'error': 'Conversation not found'}

        try:
            calls = await sync_to_async(answer_tool_approvals)(
                conversation,
                answer['messageId'],
                {each['toolCallId']: each for each in answer['answers']},
            )
        except ToolApprovalClosed:
            return {'error': _('This step is no longer waiting for your answer.')}
        await self._create_send_callback(sid, conversation.conversation_id)(
            {
                'type': 'tool_approvals_answered',
                'messageId': answer['messageId'],
                'calls': [
                    {
                        'id': call.tool_call_id,
                        'status': call.status,
                        'arguments': call.arguments,
                    }
                    for call in calls
                ],
                'approvedTools': conversation.approved_tools,
                'manualTools': conversation.manual_tools,
            }
        )
        return {'success': True}

    async def on_artifact_report(self, sid: str, data: dict) -> dict:
        """
        Hear from the owner's browser whether a new version of an artifact ran.

        Args:
            sid: Socket session ID
            data: {'conversationId': 'uuid', 'artifactId': int,
                'error': str, or None when it ran}

        Returns:
            {'success': True} or {'error': 'message'}
        """
        session = self.sessions.get(sid)
        if not session or not session['user']:
            return {'error': 'Not authenticated'}

        serializer = ArtifactReportSerializer(data=data)
        if not serializer.is_valid():
            return {'error': 'Invalid artifact report'}
        report = serializer.validated_data

        # The model reads the error, so nobody may write into someone else's turn.
        conversation = await self.conversation_service.get_conversation(
            report['conversationId'], session['user']
        )
        if (
            conversation is None
            or not await conversation.artifacts.filter(id=report['artifactId']).aexists()
        ):
            return {'error': 'Artifact not found'}

        deliver_report(report['artifactId'], report['error'])
        return {'success': True}

    # ==================== Helper Methods ====================
    
    def _create_send_callback(self, sid: str, conv_id: str):
        """
        Create a send callback for MessageCoordinator.
        
        Messages are emitted to the conversation room so all
        subscribers receive them.
        """
        async def send_callback(message: str):
            try:
                data = json.loads(message) if isinstance(message, str) else message
                await sio.emit('message', data, room=f'conversation_{conv_id}', namespace='/chat')
            except ConnectionError:
                logger.debug("Client disconnected while emitting chat message")
            except Exception:
                logger.exception(
                    "Failed to emit chat message",
                    extra={"conversation_id": conv_id},
                )
        
        return send_callback
    
    @sync_to_async
    def _get_user(self, token: str):
        """Reconnects once if the thread-local connection is stale."""
        return db_reconnect_on_stale(user_for_access_token, token)


# Register the namespace with the server
chat_namespace = ChatNamespace()
