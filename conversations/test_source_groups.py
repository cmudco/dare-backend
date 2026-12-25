"""Folders and graphs picked for a chat reach the turn as their live files."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from conversations.models import Conversation
from conversations.services.message_validation_service import MessageValidationService
from conversations.services.sharing_service import ConversationSharingService
from conversations.services.source_groups import add_group_files
from files.constants import FileStatus
from files.models import File, Folder
from knowledge_graph.models import KnowledgeGraph
from sharing.services.sharing_service import SharingService

User = get_user_model()


class SourceGroupTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(email="owner@x.com", password="pass")
        self.other = User.objects.create_user(email="other@x.com", password="pass")
        self.indexed = self.make_file("indexed.md")
        self.stored = self.make_file("stored.md", status=FileStatus.STORED)
        self.folder = Folder.objects.create(user=self.owner, name="Reports")
        self.folder.files.add(self.indexed, self.stored)
        self.graph = KnowledgeGraph.objects.create(user=self.owner, name="People")
        self.graph.files.add(self.indexed, self.stored)

    def make_file(self, name, status=FileStatus.PROCESSED):
        return File.active_objects.create(
            user=self.owner, name=name, file=name, status=status
        )

    def turn(self, user, **selection):
        data = MessageValidationService.validate_and_parse(
            {"message": "hi", **selection}
        )
        add_group_files(user, data)
        return data["file_ids"], data["embedding_ids"]

    def test_read_folder_adds_every_document_once(self):
        read, searched = self.turn(
            self.owner,
            file_ids=[self.stored.id],
            read_folder_ids=[self.folder.id],
        )
        self.assertCountEqual(read, [self.indexed.id, self.stored.id])
        self.assertEqual(searched, [])

    def test_graph_adds_only_searchable_documents(self):
        read, searched = self.turn(self.owner, graph_ids=[self.graph.id])
        self.assertEqual((read, searched), ([], [self.indexed.id]))

    def test_groups_of_another_user_resolve_to_nothing(self):
        self.assertEqual(
            self.turn(
                self.other,
                read_folder_ids=[self.folder.id],
                graph_ids=[self.graph.id],
            ),
            ([], []),
        )

    def test_picked_folders_are_saved_with_the_chat(self):
        chat = Conversation.active_objects.create(user=self.owner)
        client = APIClient()
        client.force_authenticate(self.owner)
        response = client.patch(
            f"/api/conversations/{chat.conversation_id}/",
            {"selected_folder_ids": [self.folder.id], "selected_read_folder_ids": [9]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        chat.refresh_from_db()
        self.assertEqual(chat.selected_folder_ids, [self.folder.id])
        self.assertEqual(chat.selected_read_folder_ids, [9])

    def share(self, **picked):
        chat = Conversation.active_objects.create(user=self.owner, **picked)
        SharingService.share_item(
            "conversation", chat.conversation_id, [self.other.email], self.owner
        )
        return chat

    def test_copy_gets_the_groups_files_as_they_were_when_shared(self):
        chat = self.share(
            selected_read_folder_ids=[self.folder.id],
            selected_graph_ids=[self.graph.id],
        )
        added_later = self.make_file("added-later.md")
        self.folder.files.add(added_later)
        self.graph.files.add(added_later)

        fork = ConversationSharingService.fork(chat.conversation_id, self.other)
        fork.refresh_from_db()
        self.assertCountEqual(fork.selected_file_ids, [self.indexed.id, self.stored.id])
        self.assertEqual(fork.selected_embedding_ids, [self.indexed.id])
        self.assertEqual(fork.selected_read_folder_ids, [])
        self.assertEqual(fork.selected_graph_ids, [])
        self.assertCountEqual(fork.shared_files.all(), [self.indexed, self.stored])

    def test_copy_leaves_out_files_taken_out_of_the_folder(self):
        chat = self.share(selected_read_folder_ids=[self.folder.id])
        self.folder.files.remove(self.stored)

        fork = ConversationSharingService.fork(chat.conversation_id, self.other)
        self.assertCountEqual(fork.shared_files.all(), [self.indexed])

    def test_publishing_shares_only_what_a_searched_folder_can_find(self):
        chat = Conversation.active_objects.create(
            user=self.owner, selected_folder_ids=[self.folder.id]
        )
        ConversationSharingService.toggle_publish(chat, self.owner)

        fork = ConversationSharingService.fork(chat.conversation_id, self.other)
        self.assertCountEqual(fork.shared_files.all(), [self.indexed])

        own_copy = ConversationSharingService.fork(chat.conversation_id, self.owner)
        self.assertEqual(own_copy.selected_folder_ids, [self.folder.id])

    def test_deleting_a_group_unpicks_it(self):
        chat = Conversation.active_objects.create(
            user=self.owner,
            selected_graph_ids=[self.graph.id, 0],
            selected_folder_ids=[self.folder.id],
            selected_read_folder_ids=[0, self.folder.id],
        )
        client = APIClient()
        client.force_authenticate(self.owner)
        for url in (
            f"/api/knowledge-graphs/{self.graph.id}/",
            f"/api/folders/{self.folder.id}/",
        ):
            self.assertEqual(client.delete(url).status_code, 204)
        chat.refresh_from_db()
        self.assertEqual(chat.selected_graph_ids, [0])
        self.assertEqual(chat.selected_folder_ids, [])
        self.assertEqual(chat.selected_read_folder_ids, [0])
