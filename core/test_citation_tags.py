from asgiref.sync import async_to_sync
from django.test import SimpleTestCase, TransactionTestCase

from conversations.constants import ConversationSource, SenderType
from conversations.models import Conversation, Message, Snippet
from core.services.llm_helpers.history_helpers import (
    found_for_turn,
    get_conversation_history,
)
from core.services.llm_helpers.retrieval_targets import (
    ChatRetrievalTarget,
    WorkflowRetrievalTarget,
    tags_given,
)
from core.services.llm_helpers.standard_message_helpers import _passages_given
from core.services.rag.assembler import ContextAssembler
from core.services.rag.dtos import CitationLedger, RetrievedChunk
from files.models import File
from users.models import User
from workflows.models import WorkflowRunStep


def passage(file_id, chunk_index, name="report.md"):
    return RetrievedChunk(
        text=f"Passage {chunk_index}",
        source_ref=name,
        score=0.9,
        chunk_index=chunk_index,
        source_type="document",
        file_id=str(file_id),
        file_name=name,
    )


class CitationLedgerTests(SimpleTestCase):
    def test_a_passage_keeps_its_tag_in_a_later_turn(self):
        ledger = CitationLedger()
        assembler = ContextAssembler()
        first = assembler.assemble([passage(1, 0), passage(1, 1)], citations=ledger)

        second = assembler.assemble(
            [passage(2, 0, "budget.md"), passage(1, 0)], citations=ledger
        )

        self.assertEqual([block[:4] for block in first], ["[S1]", "[S2]"])
        self.assertEqual([block[:4] for block in second], ["[S3]", "[S1]"])


class EarlierCitationsTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="tags@example.test", password="x")
        self.file = File.active_objects.create(
            user=self.user, file="files/report.md", name="report.md"
        )
        self.conversation = Conversation.active_objects.create(user=self.user)

    def reply(self, *tags):
        message = Message.active_objects.create(
            conversation=self.conversation,
            sender_type=SenderType.AI_ASSISTANT,
            message="answer",
        )
        for chunk_index, tag in tags:
            Snippet.active_objects.create(
                message=message,
                file=self.file,
                text="passage",
                similarity_score=0.9,
                chunk_index=chunk_index,
                citation_tag=tag,
            )
        return message

    def test_a_turn_starts_from_the_tags_of_the_conversations_other_replies(self):
        self.reply((0, 1), (4, 2))
        target = ChatRetrievalTarget(self.reply())

        target.reset_trace()

        source = f"file:{self.file.pk}"
        self.assertEqual(target.citations.tags, {(source, 0): 1, (source, 4): 2})
        self.assertEqual(target.citations.tag(source, 7), 3)

    def test_a_panel_numbers_its_passages_together(self):
        self.reply((0, 1), (4, 2))
        shared = CitationLedger(*tags_given(self.conversation.pk))
        seats = [WorkflowRetrievalTarget(WorkflowRunStep(), shared) for _ in range(2)]
        chairman = ChatRetrievalTarget(self.reply(), shared)
        source = f"file:{self.file.pk}"

        numbers = []
        for target, chunk_index in zip([*seats, chairman], (7, 8, 7)):
            target.reset_trace()
            numbers.append(target.citations.tag(source, chunk_index))

        self.assertEqual(numbers, [3, 4, 3])

    def test_new_numbers_start_after_those_of_replies_without_saved_tags(self):
        self.reply((0, None), (1, None), (2, None))
        self.reply((5, None))
        target = ChatRetrievalTarget(self.reply())

        target.reset_trace()

        self.assertEqual(target.citations.tag(f"file:{self.file.pk}", 0), 4)

    def test_a_socratic_bots_turn_numbers_passages_without_showing_tags(self):
        self.conversation.source = ConversationSource.SOCRATIC_BOTS
        self.conversation.save()
        target = ChatRetrievalTarget(self.reply((0, 1)))

        target.reset_trace()
        blocks = ContextAssembler().assemble(
            [passage(self.file.pk, 0), passage(self.file.pk, 4)],
            citations=target.citations,
        )

        self.assertEqual(blocks, ["report.md:\nPassage 0", "report.md:\nPassage 4"])
        source = f"file:{self.file.pk}"
        self.assertEqual(target.citations.tags, {(source, 0): 1, (source, 4): 2})

    def test_a_copied_chat_keeps_its_tags(self):
        self.reply((0, 1), (4, 2))

        copy = self.conversation.clone()

        tags = Snippet.active_objects.filter(message__conversation=copy)
        self.assertEqual(
            sorted(tags.values_list("chunk_index", "citation_tag")), [(0, 1), (4, 2)]
        )

    def test_history_says_what_a_past_answer_was_grounded_in(self):
        question = Message.active_objects.create(
            conversation=self.conversation,
            sender_type=SenderType.PLAYER,
            message="Why?",
        )
        reply = self.reply((4, 2), (0, 1))
        reply.context_trace = {
            "stages": [
                {"kind": "retrieval", "passages": ["report.md [S1] [S2]"]},
                {"kind": "memory", "count": 1},
            ]
        }
        reply.save()
        copy = self.conversation.clone()
        # The file and its passages go for good; what the answer cites stays.
        self.file.delete()

        for chat in (self.conversation, copy):
            with self.subTest(copied=chat is copy):
                Message.active_objects.create(
                    conversation=chat, sender_type=SenderType.PLAYER, message="So?"
                )
                answering = Message.active_objects.create(
                    conversation=chat, sender_type=SenderType.AI_ASSISTANT, message=""
                )
                history = async_to_sync(get_conversation_history)(
                    chat, before=answering
                )
                self.assertEqual(
                    history,
                    [
                        found_for_turn(
                            [
                                "passages from report.md [S1] [S2]",
                                "what it remembers about the user",
                            ]
                        ),
                        {"role": "user", "content": question.message},
                        {"role": "assistant", "content": reply.message},
                    ],
                )

    def test_the_sources_of_a_reply_are_read_at_once(self):
        reply = self.reply((4, 2), (0, 1), (7, 3))

        with self.assertNumQueries(1):
            passages = _passages_given.func(reply)

        self.assertEqual(passages, ["report.md [S1] [S2] [S3]"])
