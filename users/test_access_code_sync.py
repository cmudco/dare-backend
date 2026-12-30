from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from users.constants import AccessCodeProvisionerChoice, RoleChoice
from users.models import AccessCodeGroup

URL = "/users/api/internal/sync-access-code/"


@override_settings(DARE_INTERNAL_KEY="shared-secret")
class AccessCodeSyncTests(TestCase):
    def setUp(self):
        self.client = APIClient(HTTP_X_INTERNAL_KEY="shared-secret")

    def sync(self, code="TUTOR-1", **fields):
        return self.client.post(URL, {"access_code": code, **fields}, format="json")

    def test_a_signed_in_user_cannot_manage_codes(self):
        user = get_user_model().objects.create_user(
            email="user@example.test", password="test-password-123"
        )
        self.client = APIClient()
        self.client.force_authenticate(user)

        self.assertEqual(self.sync().status_code, 403)
        with override_settings(DARE_INTERNAL_KEY=""):
            self.assertEqual(self.sync().status_code, 403)
        self.assertFalse(AccessCodeGroup.objects.exists())

    def test_a_synced_code_only_makes_students(self):
        response = self.sync(default_role=RoleChoice.SUPERADMIN, max_capacity=30)

        self.assertEqual(response.status_code, 200)
        group = AccessCodeGroup.objects.get(access_code="TUTOR-1")
        self.assertEqual(group.default_role, RoleChoice.SB_USER)
        self.assertEqual(group.max_capacity, 30)

    def test_a_code_can_be_updated_deactivated_and_brought_back(self):
        self.sync(max_capacity=30)
        group = AccessCodeGroup.objects.get(access_code="TUTOR-1")

        self.sync(action="delete")
        group.refresh_from_db()
        self.assertFalse(group.is_active)

        self.sync(max_capacity=0)
        group.refresh_from_db()
        self.assertTrue(group.is_active)
        self.assertEqual(group.max_capacity, 9999)

    def test_other_registration_codes_are_never_touched(self):
        for code, role, provisioner in (
            ("STAFF", RoleChoice.RESEARCHER, AccessCodeProvisionerChoice.ADMIN),
            (
                "VOICE",
                RoleChoice.RESEARCHER,
                AccessCodeProvisionerChoice.SOCRATIC_VOICE,
            ),
        ):
            group = AccessCodeGroup.objects.create(
                access_code=code,
                max_capacity=5,
                default_role=role,
                provisioned_by=provisioner,
            )
            for action in ("sync", "delete"):
                with self.subTest(code=code, action=action):
                    self.assertEqual(self.sync(code, action=action).status_code, 409)
                    group.refresh_from_db()
                    self.assertEqual(
                        (group.default_role, group.max_capacity, group.is_active),
                        (role, 5, True),
                    )
