from django.test import TestCase
from django.urls import reverse

from conversations.models import Feedback
from notifications.models import Notification
from users.models import User


class FeedbackReplyTests(TestCase):
    def test_the_user_hears_each_new_answer_and_nothing_else(self):
        user = User.objects.create_user(email="reporter@example.test", password="x")
        self.client.force_login(
            User.objects.create_superuser(email="team@example.test", password="x")
        )
        report = Feedback.active_objects.create(
            user=user, emotion="confused", message="It stopped", page="/files"
        )
        url = reverse("admin:conversations_feedback_change", args=[report.pk])
        for reply, told in (("", 0), ("Fixed today.", 1), ("Fixed today.", 1)):
            response = self.client.post(url, {"reply": reply})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(Notification.objects.count(), told)
        news = Notification.objects.get()
        self.assertEqual((news.user_id, news.message), (user.pk, "Fixed today."))
