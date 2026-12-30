from rest_framework import serializers
from django.utils import timezone

from notifications.models import Notification, UserNotificationReadStatus
from notifications.constants import NotificationStatus, NotificationDeliveryType, NotificationCategory


class EffectiveReadAtField(serializers.DateTimeField):
    """When the current user read it; a shared notification keeps that per user."""

    def __init__(self, **kwargs):
        super().__init__(source="*", read_only=True, **kwargs)

    def to_representation(self, notification):
        request = self.context.get("request")
        read_at = notification.read_at
        if notification.user_id is None and request and request.user:
            read_at = (
                UserNotificationReadStatus.objects.filter(
                    user=request.user, notification=notification
                )
                .values_list("read_at", flat=True)
                .first()
            )
        return super().to_representation(read_at) if read_at else None


class NotificationListSerializer(serializers.ModelSerializer):
    """
    Serializer for listing notifications with essential fields
    """
    is_expired = serializers.ReadOnlyField()
    effective_status = serializers.SerializerMethodField()
    effective_read_at = EffectiveReadAtField()

    class Meta:
        model = Notification
        fields = [
            'id',
            'title',
            'message',
            'delivery_type',
            'category',
            'status',
            'effective_status',
            'action_type',
            'action_url',
            'action_label',
            'project_id',
            'progress',
            'is_banner_notification',
            'is_expired',
            'created_at',
            'read_at',
            'effective_read_at',
        ]

    def get_effective_status(self, obj):
        """Get the effective status for the current user"""
        request = self.context.get('request')
        if request and request.user:
            return obj.get_status_for_user(request.user)
        return obj.status



class NotificationDetailSerializer(serializers.ModelSerializer):
    """
    Serializer for detailed notification view
    """
    is_banner_notification = serializers.ReadOnlyField()
    is_expired = serializers.ReadOnlyField()
    user_email = serializers.EmailField(source='user.email', read_only=True)
    effective_status = serializers.SerializerMethodField()
    effective_read_at = EffectiveReadAtField()

    class Meta:
        model = Notification
        fields = [
            'id',
            'user_email',
            'title',
            'message',
            'delivery_type',
            'category',
            'status',
            'effective_status',
            'action_type',
            'action_url',
            'expires_at',
            'is_banner_notification',
            'is_expired',
            'created_at',
            'updated_at',
            'read_at',
            'effective_read_at',
        ]

    def get_effective_status(self, obj):
        """Get the effective status for the current user"""
        request = self.context.get('request')
        if request and request.user:
            return obj.get_status_for_user(request.user)
        return obj.status



class NotificationCreateSerializer(serializers.ModelSerializer):
    """
    Serializer for creating notifications
    """
    # The model also holds app paths; a client may only send a web address.
    action_url = serializers.URLField(required=False, allow_blank=True, allow_null=True)

    class Meta:
        model = Notification
        fields = [
            'user',
            'title',
            'message',
            'delivery_type',
            'category',
            'action_type',
            'action_url',
            'expires_at',
            'source',  # Target platform (DARE or SocraticBots)
        ]

    def validate(self, attrs):
        """
        Validate notification data
        """
        if attrs.get('action_type') == 'navigate' and not attrs.get('action_url'):
            raise serializers.ValidationError({
                'action_url': 'Action URL is required when action type is navigate.'
            })

        return attrs


class NotificationUpdateSerializer(serializers.ModelSerializer):
    """
    Serializer for updating notification status
    """

    class Meta:
        model = Notification
        fields = ['status']

    def update(self, instance, validated_data):
        """
        Update notification using user-specific methods for proper global notification handling
        """
        new_status = validated_data.get('status')
        request = self.context.get('request')
        
        if request and request.user:
            user = request.user
            
            if new_status == NotificationStatus.READ:
                instance.mark_as_read_for_user(user)
            elif new_status == NotificationStatus.UNREAD:
                instance.mark_as_unread_for_user(user)
            elif new_status == NotificationStatus.ARCHIVED:
                instance.archive_for_user(user)
        
        # Return the instance (it will be re-serialized with current user context)
        return instance


class NotificationIdsSerializer(serializers.Serializer):
    ids = serializers.ListField(child=serializers.IntegerField(), required=False)
