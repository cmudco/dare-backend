from django.test import TestCase
from rest_framework.test import APIClient

from files.models import File
from users.models import User
from workflows.handlers.utils.constants import NodeType
from workflows.models import Workflow

NODES = {
    NodeType.STEP: ("contentFiles", "embeddingFiles"),
    NodeType.FILE: ("files",),
}


class NodeFileOwnershipTests(TestCase):
    """A workflow reads its owner's files only, so a node can't save others'."""

    def setUp(self):
        self.user, other = (
            User.objects.create_user(email=f"{name}@example.test", password="test-only")
            for name in ("owner", "other")
        )
        self.mine, self.theirs = (
            File.active_objects.create(user=user, name="f.txt", file="files/f.txt")
            for user in (self.user, other)
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _payload(self, node_type, field, file):
        return {
            "nodes": [
                {
                    "id": "n1",
                    "type": node_type,
                    "position": {"x": 0, "y": 0},
                    "data": {"label": "Node", field: [file.pk]},
                }
            ],
            "edges": [],
        }

    def test_creating_and_updating_a_node_accepts_only_own_files(self):
        for node_type, fields in NODES.items():
            for field in fields:
                with self.subTest(node_type=node_type, field=field):
                    refused = self._create(node_type, field, self.theirs)
                    self.assertEqual(refused.status_code, 400)

                    created = self._create(node_type, field, self.mine)
                    self.assertEqual(created.status_code, 201, created.data)

                    workflow = Workflow.objects.get(pk=created.data["id"])
                    update = self.client.patch(
                        f"/api/workflows/{workflow.pk}/",
                        self._payload(node_type, field, self.theirs),
                        format="json",
                    )
                    self.assertEqual(update.status_code, 400)

    def _create(self, node_type, field, file):
        return self.client.post(
            "/api/workflows/", self._payload(node_type, field, file), format="json"
        )
