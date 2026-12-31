from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from assessments.models import Assessment, AssessmentEnrollment
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from users.models import AccessCodeGroup


class AssessmentFixtures:
    """An owner, a group with one member, and helpers to place the window around now."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = cls.make_user("owner@example.com")
        cls.group = AccessCodeGroup.objects.create(
            access_code="HP-MID2", max_capacity=10, group_owner=cls.owner
        )
        cls.member = cls.make_user("member@example.com", group=cls.group)
        cls.outsider = cls.make_user("outsider@example.com")

    @staticmethod
    def make_user(email, group=None):
        return get_user_model().objects.create_user(
            email=email, password="x", access_code_group=group
        )

    def make_assessment(self, *, starts_in=-10, lasts=60, group=None, **fields):
        """An assessment starting ``starts_in`` minutes from now, ``lasts`` minutes long."""
        starts_at = timezone.now() + timedelta(minutes=starts_in)
        return Assessment.objects.create(
            group=group or self.group,
            title=fields.pop("title", "Midterm 2"),
            starts_at=starts_at,
            ends_at=starts_at + timedelta(minutes=lasts),
            **fields,
        )

    def enroll(self, assessment, user):
        return AssessmentEnrollment.objects.create(assessment=assessment, user=user)

    def client_for(self, user) -> APIClient:
        """A client carrying a real access token, as the browser sends it."""
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
        return client

    def make_chat(self, user, assessment=None, *turns, title="Chat"):
        """A chat holding ``turns`` as alternating student and assistant messages."""
        chat = Conversation.active_objects.create(
            user=user, title=title, assessment=assessment
        )
        for index, text in enumerate(turns):
            Message.active_objects.create(
                conversation=chat,
                message=text,
                sender_type=(
                    SenderType.AI_ASSISTANT if index % 2 else SenderType.PLAYER
                ),
            )
        return chat


class AssessmentTestCase(AssessmentFixtures, TestCase):
    pass


class AssessmentSocketTestCase(AssessmentFixtures, TransactionTestCase):
    """For async code whose database calls would close a TestCase's transaction."""

    def setUp(self):
        self.setUpTestData()
