"""Student and instructor endpoints: shapes, ownership and what never leaks."""

from datetime import timedelta

from django.utils import timezone

from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
    turn_into_drafts,
)
from assessments.constants import AssessmentFeature, JoinRefusal
from assessments.models import Assessment
from assessments.tests.base import AssessmentTestCase
from conversations.constants import SenderType
from conversations.models import Message
from prompts.models import Prompt
from users.models import AccessCodeGroup

MINE_URL = "/api/assessments/mine/"
JOIN_URL = "/api/assessments/join/"
OWNED_URL = "/api/assessments/owned/"


class MyAssessmentsTests(AssessmentTestCase):
    def test_running_assessment_comes_without_the_master_prompt(self):
        assessment = self.make_assessment(
            master_prompt="Secret instructions",
            student_note="Cite your sources.",
            allowed_features=[AssessmentFeature.WEB_SEARCH],
        )

        response = self.client_for(self.member).get(MINE_URL)

        self.assertEqual(response.status_code, 200)
        self.assertIn("server_time", response.data)
        running = response.data["running"]
        self.assertEqual(
            set(running),
            {
                "id",
                "title",
                "starts_at",
                "ends_at",
                "student_note",
                "allowed_features",
                "instructor",
            },
        )
        self.assertEqual(running["id"], assessment.pk)
        self.assertEqual(response.data["upcoming"], [])
        self.assertNotIn("Secret instructions", str(response.data))

    def test_assessment_yet_to_start_is_upcoming(self):
        assessment = self.make_assessment(starts_in=30)

        response = self.client_for(self.member).get(MINE_URL)

        self.assertIsNone(response.data["running"])
        (upcoming,) = response.data["upcoming"]
        self.assertEqual(upcoming["id"], assessment.pk)

    def test_ended_assessment_is_gone(self):
        self.make_assessment(starts_in=-90)

        response = self.client_for(self.member).get(MINE_URL)

        self.assertIsNone(response.data["running"])
        self.assertEqual(response.data["upcoming"], [])

    def test_user_outside_every_assessment_has_none(self):
        self.make_assessment()

        response = self.client_for(self.outsider).get(MINE_URL)

        self.assertIsNone(response.data["running"])
        self.assertEqual(response.data["upcoming"], [])

    def test_requires_sign_in(self):
        self.assertEqual(self.client.get(MINE_URL).status_code, 401)


class JoinAssessmentTests(AssessmentTestCase):
    def test_joining_returns_the_assessment(self):
        assessment = self.make_assessment(starts_in=30)

        response = self.client_for(self.outsider).post(
            JOIN_URL, {"accessCode": " HP-MID2 "}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], assessment.pk)

    def test_refusal_names_its_reason(self):
        response = self.client_for(self.outsider).post(
            JOIN_URL, {"accessCode": "NOPE"}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], JoinRefusal.NO_ASSESSMENT)

    def test_locked_student_can_still_join_another_assessment(self):
        self.make_assessment()
        other_group = AccessCodeGroup.objects.create(
            access_code="LAW-1", max_capacity=5
        )
        self.make_assessment(group=other_group, starts_in=600)

        response = self.client_for(self.member).post(
            JOIN_URL, {"accessCode": "LAW-1"}, format="json"
        )

        self.assertEqual(response.status_code, 200)


class OwnerSettingsTests(AssessmentTestCase):
    def settings(self, **overrides):
        starts_at = timezone.now() + timedelta(days=1)
        return {
            "isActive": True,
            "title": "Midterm 2",
            "startsAt": starts_at.isoformat(),
            "endsAt": (starts_at + timedelta(minutes=90)).isoformat(),
            "masterPrompt": "Guide, don't answer.",
            "savedPrompt": None,
            "studentNote": "",
            "allowedFeatures": ["web_search", "web_search"],
            **overrides,
        }

    def url(self, group=None):
        return f"{OWNED_URL}{(group or self.group).pk}/"

    def test_owner_sees_their_groups_with_no_assessment_yet(self):
        response = self.client_for(self.owner).get(OWNED_URL)

        self.assertEqual(response.status_code, 200)
        (group,) = response.data
        self.assertEqual(group["access_code"], "HP-MID2")
        self.assertIsNone(group["assessment"])

    def test_first_save_creates_the_assessment(self):
        response = self.client_for(self.owner).put(
            self.url(), self.settings(), format="json"
        )

        self.assertEqual(response.status_code, 200)
        assessment = Assessment.objects.get(group=self.group)
        self.assertEqual(assessment.master_prompt, "Guide, don't answer.")
        self.assertEqual(assessment.allowed_features, ["web_search"])
        self.assertEqual(
            response.data["assessment"]["master_prompt"], "Guide, don't answer."
        )

    def test_picked_prompt_becomes_the_master_prompt(self):
        prompt = Prompt(
            user=self.owner, title="Socratic tutor", content="Ask, don't tell."
        )
        prompt.save()

        response = self.client_for(self.owner).put(
            self.url(), self.settings(savedPrompt=prompt.pk), format="json"
        )

        saved = response.data["assessment"]
        self.assertEqual(saved["saved_prompt"], prompt.pk)
        self.assertEqual(saved["saved_prompt_title"], "Socratic tutor")
        self.assertEqual(saved["master_prompt"], "Ask, don't tell.")

    def test_written_prompt_has_no_saved_prompt(self):
        response = self.client_for(self.owner).put(
            self.url(), self.settings(), format="json"
        )

        saved = response.data["assessment"]
        self.assertIsNone(saved["saved_prompt"])
        self.assertIsNone(saved["saved_prompt_title"])
        self.assertEqual(saved["master_prompt"], "Guide, don't answer.")

    def test_another_users_prompt_is_refused(self):
        prompt = Prompt(user=self.outsider, title="Theirs", content="Not yours.")
        prompt.save()

        response = self.client_for(self.owner).put(
            self.url(), self.settings(savedPrompt=prompt.pk), format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Assessment.objects.filter(group=self.group).exists())

    def test_second_save_replaces_the_settings(self):
        client = self.client_for(self.owner)
        client.put(self.url(), self.settings(), format="json")

        client.put(
            self.url(),
            self.settings(isActive=False, title="Final", allowedFeatures=[]),
            format="json",
        )

        assessment = Assessment.objects.get(group=self.group)
        self.assertFalse(assessment.is_active)
        self.assertEqual(assessment.title, "Final")
        self.assertEqual(assessment.allowed_features, [])

    def test_end_must_follow_start(self):
        settings = self.settings()
        settings["endsAt"] = settings["startsAt"]

        response = self.client_for(self.owner).put(self.url(), settings, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("ends_at", response.data)
        self.assertFalse(Assessment.objects.exists())

    def test_unknown_feature_is_rejected(self):
        response = self.client_for(self.owner).put(
            self.url(), self.settings(allowedFeatures=["research"]), format="json"
        )

        self.assertEqual(response.status_code, 400)

    def test_another_users_group_is_not_found(self):
        response = self.client_for(self.member).put(
            self.url(), self.settings(), format="json"
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(Assessment.objects.exists())

    def test_requires_sign_in(self):
        self.assertEqual(self.client.get(OWNED_URL).status_code, 401)


class TranscriptTests(AssessmentTestCase):
    def setUp(self):
        self.assessment = self.make_assessment()
        self.exam_chat = self.make_chat(
            self.member,
            self.assessment,
            "What did the Court hold?",
            "It upheld the mandate as a tax.",
            title="Question 1",
        )
        self.make_chat(self.member, None, "A private chat", title="Private")
        self.base_url = f"{OWNED_URL}{self.group.pk}/"

    def test_participants_count_only_assessment_chats(self):
        response = self.client_for(self.owner).get(f"{self.base_url}participants/")

        self.assertEqual(response.status_code, 200)
        (student,) = response.data
        self.assertEqual(student["email"], "member@example.com")
        self.assertEqual(student["conversation_count"], 1)
        self.assertEqual(student["message_count"], 1)

    def test_transcript_holds_assessment_messages_in_order(self):
        response = self.client_for(self.owner).get(f"{self.base_url}transcript/")

        self.assertEqual(
            [(row["role"], row["text"]) for row in response.data],
            [
                ("student", "What did the Court hold?"),
                ("assistant", "It upheld the mandate as a tax."),
            ],
        )

    def test_the_record_names_what_a_reply_made(self):
        reply = self.exam_chat.messages.get(sender_type=SenderType.AI_ASSISTANT)

        def make(kind, title):
            return create_artifact_sync(
                conversation=self.exam_chat,
                message=reply,
                title=title,
                content="x",
                kind=kind,
                source_tool="make",
            )

        make("slides", "Of an answer that was written anew")
        turn_into_drafts(reply)
        make("visual", "How a bill passes")
        page = make("page", "Draft")
        create_artifact_version_sync(page, title="The mandate, step by step")
        made = "Visual: How a bill passes; Page: The mandate, step by step"

        client = self.client_for(self.owner)
        rows = client.get(f"{self.base_url}transcript/").data
        csv_file = client.get(f"{self.base_url}export/").content.decode()

        self.assertEqual([row["made"] for row in rows], ["", made])
        self.assertIn(f'"{made}"', csv_file)

    def test_deleted_messages_and_chats_stay_in_the_transcript(self):
        self.exam_chat.messages.first().soft_delete()
        self.exam_chat.soft_delete()

        response = self.client_for(self.owner).get(f"{self.base_url}transcript/")

        self.assertEqual(len(response.data), 2)
        self.assertTrue(all(row["is_deleted"] for row in response.data))

    def test_transcript_filters_by_student(self):
        self.enroll(self.assessment, self.outsider)
        self.make_chat(self.outsider, self.assessment, "Another student's question")
        url = f"{self.base_url}transcript/"

        response = self.client_for(self.owner).get(url, {"student": self.outsider.pk})

        self.assertEqual(
            [row["text"] for row in response.data], ["Another student's question"]
        )

    def test_export_is_a_csv_that_cannot_run_formulas(self):
        Message.active_objects.filter(conversation=self.exam_chat).update(
            message='=HYPERLINK("https://example.com")'
        )

        response = self.client_for(self.owner).get(f"{self.base_url}export/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv")
        body = response.content.decode()
        self.assertIn(
            "student_name,student_email,conversation_id", body.splitlines()[0]
        )
        self.assertIn("'=HYPERLINK", body)
        self.assertNotIn(",=HYPERLINK", body)

    def test_export_names_the_exam_and_date_and_is_readable_cross_origin(self):
        started = timezone.localdate(self.assessment.starts_at).isoformat()

        response = self.client_for(self.owner).get(
            f"{self.base_url}export/", HTTP_ORIGIN="http://localhost:5173"
        )

        self.assertEqual(
            response["Content-Disposition"],
            f'attachment; filename="transcript-midterm-2-all-students-{started}.csv"',
        )
        self.assertIn("Content-Disposition", response["Access-Control-Expose-Headers"])

    def test_export_of_one_student_names_them_and_holds_only_their_chats(self):
        self.member.first_name, self.member.last_name = "Priya", "Raman"
        self.member.save()
        self.make_chat(self.outsider, self.assessment, "Another student's question")
        self.enroll(self.assessment, self.outsider)
        started = timezone.localdate(self.assessment.starts_at).isoformat()

        response = self.client_for(self.owner).get(
            f"{self.base_url}export/", {"student": self.member.pk}
        )

        self.assertEqual(
            response["Content-Disposition"],
            f'attachment; filename="transcript-midterm-2-priya-raman-{started}.csv"',
        )
        body = response.content.decode()
        self.assertIn("Priya Raman,member@example.com", body)
        self.assertNotIn("outsider@example.com", body)

    def test_export_refuses_a_student_outside_the_assessment(self):
        response = self.client_for(self.owner).get(
            f"{self.base_url}export/", {"student": self.outsider.pk}
        )

        self.assertEqual(response.status_code, 404)

    def test_student_cannot_read_transcripts(self):
        client = self.client_for(self.outsider)

        for path in ("participants/", "transcript/", "export/"):
            self.assertEqual(client.get(f"{self.base_url}{path}").status_code, 404)

    def test_group_without_an_assessment_has_no_transcript(self):
        other_group = AccessCodeGroup.objects.create(
            access_code="EMPTY", max_capacity=5, group_owner=self.owner
        )

        response = self.client_for(self.owner).get(
            f"{OWNED_URL}{other_group.pk}/transcript/"
        )

        self.assertEqual(response.status_code, 404)
