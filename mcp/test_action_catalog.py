"""An endpoint that is added to DARE is offered by itself, within fixed limits."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import path
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.routers import DefaultRouter
from rest_framework.views import APIView

from files.models import Tag
from mcp.domain.ask_dare import Effect, Note, told
from mcp.domain.dare_actions import LeftOut
from mcp.domain.resources import RESOURCES, Resource
from mcp.services.action_catalog import catalog
from mcp.services.dare_actions import (
    NOT_KNOWN,
    ActionInvalid,
    Detail,
    prepare,
    run,
    undo,
)
from mcp.services.dare_api import ApiRefused


class FlashcardSerializer(serializers.ModelSerializer):
    label = serializers.CharField(max_length=40, help_text="What the card asks.")
    is_published = serializers.BooleanField(required=False, write_only=True)

    class Meta:
        model = Tag
        fields = ["id", "label", "is_published"]


class FlashcardViewSet(viewsets.ModelViewSet):
    """Cards to learn from."""

    serializer_class = FlashcardSerializer
    permission_classes = [IsAuthenticated]
    lookup_value_regex = r"\d+"

    def get_queryset(self):
        return Tag.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @action(detail=False, methods=["get"])
    def due(self, request):
        """The cards to learn today."""
        return Response({"due": self.get_queryset().count()})

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def shuffle(self, request, pk=None):
        """Mix the answers of a card."""
        return Response({"id": self.get_object().pk})

    @extend_schema(request=None)
    @action(detail=False, methods=["post"])
    def shuffle_deck(self, request):
        """Mix the whole deck."""
        return Response({"done": True})

    @extend_schema(request=None)
    @action(detail=False, methods=["post"])
    def wipe_all(self, request):
        """Start again from nothing."""

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def retire(self, request, pk=None):
        """Tidy up a card nobody uses.

        Its answers are deleted for good.
        """

    @action(detail=False, methods=["get"])
    def reset(self, request):
        """Forget what was learned."""

    @extend_schema(request=None)
    @action(
        detail=False,
        methods=["post"],
        permission_classes=[IsAuthenticated & IsAdminUser],
    )
    def audit(self, request):
        """Check the cards of everyone."""

    @extend_schema(responses={200: FlashcardSerializer})
    @action(detail=True, methods=["post"])
    def grade(self, request, pk=None):
        """Say how well the user knew the answer."""

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def flip(self, request, pk=None):
        pass

    @extend_schema(request=inline_serializer("Scan", {"scan": serializers.FileField()}))
    @action(detail=False, methods=["post"])
    def scan(self, request):
        """Read cards from a photo."""

    @extend_schema(exclude=True)
    @action(detail=False, methods=["get"])
    def secret(self, request):
        """Not for the API description."""


class HintViewSet(FlashcardViewSet):
    """Hints live inside a card."""


class MarkViewSet(FlashcardViewSet):
    """Marks have an address among the cards."""


class NeedsUserSerializer(FlashcardSerializer):
    def get_fields(self):
        raise TypeError(f"No cards for {self.context['request'].user}")


class BrokenViewSet(FlashcardViewSet):
    """Cannot be described without a user."""

    serializer_class = NeedsUserSerializer


class PurgeCacheView(APIView):
    def get(self, request):
        """Start with fresh cards."""


router = DefaultRouter()
router.register("api/flashcards", FlashcardViewSet, basename="flashcard")
router.register(r"api/flashcards/(?P<card_pk>\d+)/hints", HintViewSet, basename="hint")
router.register("api/flashcards/marks", MarkViewSet, basename="mark")
router.register("api/broken-cards", BrokenViewSet, basename="broken")
router.register("api/payments", FlashcardViewSet, basename="payment")
urlpatterns = [
    path("api/flashcards/purge-cache/", PurgeCacheView.as_view()),
    *router.urls,
]

FLASHCARDS = Resource("Flashcards", "flashcard", "flashcard_id", "list_flashcards")


@override_settings(ROOT_URLCONF="mcp.test_action_catalog")
@patch.dict(RESOURCES, {"/api/flashcards/": FLASHCARDS})
class NewEndpointTests(TestCase):
    """One row in the table of resources, and no note at all."""

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.user = users.create_user(email="cards@example.com", password="x")
        other = users.create_user(email="others@example.com", password="x")
        cls.card = Tag.objects.create(user=cls.user, label="Capital of Ohio")
        cls.foreign = Tag.objects.create(user=other, label="Not yours")

    def setUp(self):
        catalog.cache_clear()
        self.addCleanup(catalog.cache_clear)

    def test_it_is_offered_in_words_that_follow_from_the_api(self):
        actions = catalog().actions
        self.assertEqual(
            {name: (a.method, a.does) for name, a in actions.items()},
            {
                "list_flashcards": ("GET", "The user's flashcards."),
                "read_flashcard": ("GET", "Read one flashcard."),
                "read_flashcard_due": ("GET", "The cards to learn today."),
                "create_flashcard": ("POST", "Make a new flashcard."),
                "change_flashcard": ("PATCH", "Change a flashcard."),
                "shuffle_flashcard": ("POST", "Mix the answers of a card."),
                "shuffle_deck_flashcard": ("POST", "Mix the whole deck."),
            },
        )
        # Publishing is for a note to offer.
        self.assertEqual(
            actions["create_flashcard"].schema()["properties"],
            {
                "label": {
                    "type": "string",
                    "maxLength": 40,
                    "minLength": 1,
                    "description": "What the card asks.",
                }
            },
        )

    def test_what_stays_out_has_its_reason(self):
        reasons = {
            (endpoint.method, endpoint.handler): reason
            for endpoint, reason in catalog().left_out
            if not {"hints", "marks"} & set(endpoint.words)
        }
        self.assertEqual(
            reasons,
            {
                ("DELETE", "destroy"): LeftOut.DELETES,
                ("PUT", "update"): LeftOut.REPLACES,
                ("POST", "wipe_all"): LeftOut.DELETES,
                ("POST", "retire"): LeftOut.DELETES,
                ("GET", "reset"): LeftOut.DELETES,
                ("GET", "get"): LeftOut.DELETES,
                ("POST", "audit"): LeftOut.ADMINS,
                ("POST", "grade"): LeftOut.NO_FIELDS,
                ("POST", "flip"): LeftOut.NO_DESCRIPTION,
                ("POST", "scan"): LeftOut.FILES,
            },
        )

    def test_what_lives_inside_another_thing_needs_a_row_of_its_own(self):
        inside = [
            reason
            for endpoint, reason in catalog().left_out
            if {"hints", "marks"} & set(endpoint.words)
            and endpoint.handler in ("partial_update", "shuffle", "due")
        ]
        self.assertEqual(inside, [LeftOut.INSIDE] * 6)

        catalog.cache_clear()
        hints = Resource("Flashcards", "hint", "hint_id", "list_hints")
        with patch.dict(RESOURCES, {"/api/flashcards/{card}/hints/": hints}):
            change = catalog().actions["change_hint"]
        self.assertEqual(change.path, "/api/flashcards/{card_pk}/hints/{hint_id}/")
        self.assertEqual(change.record, change.path)
        self.assertEqual(change.title, "Change the hint “{hint_id}”")
        self.assertEqual(
            change.inputs["card_pk"].schema["description"], "Id from list_flashcards."
        )

    def test_one_that_cannot_be_read_costs_only_itself(self):
        broken = Resource("Flashcards", "broken card")
        with patch.dict(RESOURCES, {"/api/broken-cards/": broken}), self.assertLogs(
            "mcp.services.action_catalog", "ERROR"
        ):
            found = catalog()
        self.assertIn("GET /api/broken-cards/", found.unreadable)
        self.assertIn("create_flashcard", found.actions)

    def test_a_lookup_answers_and_a_change_is_a_card_that_waits(self):
        self.assertEqual(run(self.user, "read_flashcard_due", {}).result, {"due": 1})

        card = prepare(self.user, "shuffle_flashcard", {"flashcard_id": self.card.pk})
        self.assertEqual(card.title, "Shuffle: flashcard “Capital of Ohio”")
        self.assertEqual(
            card.details,
            [Detail("What it does", "Mix the answers of a card."), NOT_KNOWN],
        )
        self.assertTrue(card.asks_first)
        self.assertFalse(card.action.can_undo)

        deck = prepare(self.user, "shuffle_deck_flashcard", {})
        self.assertEqual(deck.title, "Shuffle deck: flashcards")
        self.assertEqual(run(self.user, "shuffle_deck_flashcard", {}).page, "")

    def test_a_change_of_fields_can_be_undone(self):
        inputs = {"flashcard_id": self.card.pk, "label": "Capital of Utah"}
        card = prepare(self.user, "change_flashcard", inputs)
        self.assertEqual(card.title, "Change the flashcard “Capital of Ohio”")
        self.assertTrue(card.action.can_undo)

        done = run(self.user, "change_flashcard", inputs)
        self.card.refresh_from_db()
        self.assertEqual(self.card.label, "Capital of Utah")
        undo(self.user, "change_flashcard", inputs, done.before, done.after)
        self.card.refresh_from_db()
        self.assertEqual(self.card.label, "Capital of Ohio")

    def test_the_card_of_somebody_else_stays_out_of_reach(self):
        for name, inputs in (
            ("shuffle_flashcard", {"flashcard_id": self.foreign.pk}),
            ("change_flashcard", {"flashcard_id": self.foreign.pk, "label": "Mine"}),
        ):
            with self.subTest(name), self.assertRaises(ApiRefused):
                prepare(self.user, name, inputs)
        with self.assertRaises(ActionInvalid):
            prepare(self.user, "change_flashcard", {"flashcard_id": self.card.pk})

    def test_a_note_says_it_better_but_cannot_allow_a_delete(self):
        notes = {
            "shuffle": Note(name="mix_card", does="Mix one.", effect=Effect.ADDS),
            "destroy": Note(name="delete_card"),
            "wipe_all": Note(name="start_again", effect=Effect.ADDS),
        }
        with patch.object(FlashcardViewSet, "ask_dare", notes, create=True):
            actions = catalog().actions
        self.assertEqual(actions["mix_card"].does, "Mix one.")
        self.assertFalse(actions["mix_card"].asks_first)
        self.assertFalse({"delete_card", "start_again"} & actions.keys())

    def test_a_wrong_note_takes_nothing_else_away(self):
        notes = {
            "partial_update": Note(inputs={"colour": told("Its colour.")}),
            "shuffle": Note(name="list_flashcards"),
            "list": Note(),
            "renamed": Note(),
        }
        with patch.object(
            FlashcardViewSet, "ask_dare", notes, create=True
        ), self.assertLogs("mcp.services.action_catalog", "ERROR"):
            found = catalog()
        reasons = {e.handler: r for e, r in found.left_out if r != LeftOut.INSIDE}
        self.assertEqual(reasons["partial_update"], LeftOut.BROKEN)
        self.assertEqual(reasons["shuffle"], LeftOut.SAME_NAME)
        self.assertIn("create_flashcard", found.actions)
        self.assertIn("FlashcardViewSet.renamed", found.stale_notes)
