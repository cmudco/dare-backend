from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from notifications.constants import NotificationStatus
from notifications.models import Notification

User = get_user_model()


class NotificationHistoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="notification-owner@example.com",
            password="password",
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.unread = Notification.objects.create(
            user=self.user,
            title="Unread notification",
            message="Unread",
        )
        self.read = Notification.objects.create(
            user=self.user,
            title="Read notification",
            message="Read",
            status=NotificationStatus.READ,
        )
        self.archived = Notification.objects.create(
            user=self.user,
            title="Archived notification",
            message="Archived",
            status=NotificationStatus.ARCHIVED,
        )

    def test_default_list_only_returns_unread_notifications(self):
        response = self.client.get("/api/notifications/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [notification["id"] for notification in response.data["results"]],
            [self.unread.pk],
        )

    def test_include_read_returns_active_notification_history(self):
        response = self.client.get("/api/notifications/?include_read=true")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {notification["id"] for notification in response.data["results"]},
            {self.unread.pk, self.read.pk},
        )


class NotificationOwnershipTests(TestCase):
    """People manage their own notifications; notices to others come from staff."""

    def setUp(self):
        self.user = User.objects.create_user(email="ranger@example.com", password="pw")
        self.other = User.objects.create_user(email="guide@example.com", password="pw")
        self.staff = User.objects.create_user(
            email="staff@example.com", password="pw", is_staff=True
        )
        self.notice = Notification.objects.create(title="Maintenance", message="Friday")
        self.own = Notification.objects.create(
            user=self.user, title="Shared with you", message="A file"
        )

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def titles(self, user):
        response = self.client_for(user).get("/api/notifications/")
        return {row["title"] for row in response.json()["results"]}

    def test_only_staff_send_notifications(self):
        payload = {"title": "Hello", "message": "Read this", "user": self.other.id}

        refused = self.client_for(self.user).post("/api/notifications/", payload)
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(self.titles(self.other), {"Maintenance"})

        sent = self.client_for(self.staff).post("/api/notifications/", payload)
        self.assertEqual(sent.status_code, 201)
        self.assertEqual(self.titles(self.other), {"Maintenance", "Hello"})

    def test_deleting_a_notice_hides_it_only_for_that_person(self):
        client = self.client_for(self.user)

        response = client.delete(f"/api/notifications/{self.notice.id}/")

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.titles(self.user), {"Shared with you"})
        self.assertEqual(self.titles(self.other), {"Maintenance"})

    def test_deleting_an_own_notification_removes_it(self):
        self.client_for(self.user).delete(f"/api/notifications/{self.own.id}/")

        self.assertFalse(Notification.active_objects.filter(id=self.own.id).exists())

    def test_clearing_all_hides_notices_only_for_that_person(self):
        response = self.client_for(self.user).delete("/api/notifications/clear-all/")

        self.assertEqual(response.data["cleared_count"], 2)
        self.assertEqual(self.titles(self.user), set())
        self.assertEqual(self.titles(self.other), {"Maintenance"})
