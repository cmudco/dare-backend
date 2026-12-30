from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from notifications.constants import NotificationCategory, NotificationStatus
from notifications.models import Notification
from notifications.services import announce, notify, occurrence, settle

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

    def test_only_what_the_user_was_shown_is_marked_as_read(self):
        other = User.objects.create_user(email="other@example.com", password="password")
        arrived_since, not_theirs = (
            Notification.objects.create(user=user, title="Later", message="Later")
            for user in (self.user, other)
        )
        response = self.client.post(
            "/api/notifications/mark-all-read/",
            {"ids": [self.unread.pk, not_theirs.pk]},
            format="json",
        )

        self.assertEqual(response.data["updated_count"], 1)
        for notification, status in (
            (self.unread, NotificationStatus.READ),
            (arrived_since, NotificationStatus.UNREAD),
            (not_theirs, NotificationStatus.UNREAD),
        ):
            notification.refresh_from_db()
            self.assertEqual(notification.status, status)

    def test_what_another_platform_shows_stays_unread(self):
        elsewhere = Notification.objects.create(
            user=self.user, title="A bot", message="", source="SocraticBots"
        )
        self.client.post("/api/notifications/mark-all-read/")
        elsewhere.refresh_from_db()
        self.unread.refresh_from_db()
        self.assertEqual(
            (elsewhere.status, self.unread.status),
            (NotificationStatus.UNREAD, NotificationStatus.READ),
        )

    def test_only_what_is_named_is_cleared(self):
        self.client.delete(
            "/api/notifications/clear-all/", {"ids": [self.read.pk]}, format="json"
        )
        response = self.client.get("/api/notifications/?include_read=true")
        self.assertEqual(
            [item["id"] for item in response.data["results"]], [self.unread.pk]
        )


class NotifyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="news@example.com", password="x")

    def send(self, **news):
        news = {
            "title": "“Papers” is running",
            "message": "1 of 4 files done.",
            "category": NotificationCategory.INFO,
            "path": "/workflows/7/edit",
            **news,
        }
        with (
            patch("notifications.services.publish") as publish,
            self.captureOnCommitCallbacks(execute=True),
        ):
            notify(self.user.pk, **news)
        return publish

    def test_the_browser_gets_what_the_rest_api_returns(self):
        publish = self.send(progress=25)
        (event, payload), target = publish.call_args
        self.assertEqual(
            (event, target["room"]), ("notification", f"user_{self.user.pk}")
        )
        client = APIClient()
        client.force_authenticate(self.user)
        listed = client.get("/api/notifications/?include_read=true").json()["results"]
        self.assertEqual(listed, [payload])
        self.assertEqual(
            (payload["actionUrl"], payload["progress"]), ("/workflows/7/edit", 25)
        )

    def test_news_that_cannot_be_sent_does_not_break_what_it_is_about(self):
        with (
            patch("notifications.services.publish", side_effect=ConnectionError),
            self.assertLogs("django.test", "ERROR"),
            self.captureOnCommitCallbacks(execute=True),
        ):
            notify(self.user.pk, title="T", message="", category="info")
            announce(settle, self.user.pk)
        self.assertEqual(Notification.objects.count(), 1)

    def test_what_is_settled_stops_asking_in_every_tab(self):
        self.send(key=occurrence("approval:1"), action_label="Review it")
        with (
            patch("notifications.services.publish") as publish,
            self.captureOnCommitCallbacks(execute=True),
        ):
            settle(self.user.pk, "approval:12", "approval:1")
            settle(self.user.pk, "approval:1")
        publish.assert_called_once()
        payload = publish.call_args.args[1]
        client = APIClient()
        client.force_authenticate(self.user)
        listed = client.get("/api/notifications/?include_read=true").json()["results"]
        self.assertEqual(listed, [payload])
        self.assertEqual(payload["status"], NotificationStatus.READ)

    def test_later_news_about_the_same_thing_replaces_the_earlier(self):
        self.send(key="batch:1", progress=25)
        running = Notification.objects.get()
        # Work under way does not count as unread.
        self.assertEqual(running.status, NotificationStatus.READ)

        self.send(key="batch:1", title="“Papers” is finished", progress=None)
        finished = Notification.objects.get()
        self.assertEqual(
            (finished.pk, finished.title, finished.status),
            (running.pk, "“Papers” is finished", NotificationStatus.UNREAD),
        )

    def test_a_cleared_job_comes_back_only_with_its_result(self):
        self.send(key="batch:1", progress=25)
        Notification.objects.update(is_deleted=True)
        self.send(key="batch:1", progress=50).assert_not_called()
        self.send(key="batch:1", progress=None).assert_called_once()

    def test_the_same_news_twice_is_sent_once(self):
        self.send(key="service:1").assert_called_once()
        self.send(key="service:1").assert_not_called()
        # Without a key every call is an occurrence of its own.
        self.send().assert_called_once()
        self.send().assert_called_once()

    def test_a_client_cannot_store_a_script_as_a_link(self):
        client = APIClient()
        client.force_authenticate(
            User.objects.create_user(email="staff@example.com", is_staff=True)
        )
        for url, expected in (("javascript:alert(1)", 400), ("https://cmu.edu", 201)):
            response = client.post(
                "/api/notifications/",
                {
                    "title": "x",
                    "message": "x",
                    "actionType": "navigate",
                    "actionUrl": url,
                },
                format="json",
            )
            self.assertEqual(response.status_code, expected, url)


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
