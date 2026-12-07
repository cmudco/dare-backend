"""Who an assessment locks, when, and how a student joins by code."""

from assessments.constants import JoinRefusal
from assessments.models import AssessmentEnrollment
from assessments.services.participation import (
    JoinRefused,
    join_by_code,
    open_assessments,
    participants,
    running_assessment_for,
)
from assessments.tests.base import AssessmentTestCase
from users.models import AccessCodeGroup


class RunningAssessmentTests(AssessmentTestCase):
    def test_group_member_is_locked_while_the_window_runs(self):
        assessment = self.make_assessment()

        self.assertEqual(running_assessment_for(self.member), assessment)

    def test_enrolled_student_from_another_group_is_locked(self):
        assessment = self.make_assessment()
        self.enroll(assessment, self.outsider)

        self.assertEqual(running_assessment_for(self.outsider), assessment)

    def test_nobody_else_is_locked(self):
        self.make_assessment()

        self.assertIsNone(running_assessment_for(self.outsider))

    def test_owner_is_never_locked_by_their_own_assessment(self):
        self.owner.access_code_group = self.group
        self.owner.save(update_fields=["access_code_group"])
        self.make_assessment()

        self.assertIsNone(running_assessment_for(self.owner))

    def test_nothing_runs_before_the_start_or_after_the_end(self):
        upcoming = self.make_assessment(starts_in=30)
        self.assertIsNone(running_assessment_for(self.member))
        self.assertEqual(list(open_assessments(self.member)), [upcoming])

        upcoming.delete()
        self.make_assessment(starts_in=-120, lasts=60)
        self.assertIsNone(running_assessment_for(self.member))
        self.assertEqual(list(open_assessments(self.member)), [])

    def test_switched_off_assessment_locks_nobody(self):
        self.make_assessment(is_active=False)

        self.assertIsNone(running_assessment_for(self.member))

    def test_participants_are_members_and_enrolled_students_without_the_owner(self):
        assessment = self.make_assessment()
        self.enroll(assessment, self.outsider)

        self.assertCountEqual(participants(assessment), [self.member, self.outsider])


class JoinByCodeTests(AssessmentTestCase):
    def test_joining_enrolls_and_takes_one_seat(self):
        assessment = self.make_assessment(starts_in=30)

        joined = join_by_code(self.outsider, "HP-MID2")

        self.assertEqual(joined, assessment)
        self.assertTrue(
            AssessmentEnrollment.objects.filter(
                assessment=assessment, user=self.outsider
            ).exists()
        )
        self.group.refresh_from_db()
        self.assertEqual(self.group.current_usage, 1)
        self.assertEqual(self.outsider.access_code_group, None)

    def test_joining_twice_takes_no_second_seat(self):
        self.make_assessment(starts_in=30)

        join_by_code(self.outsider, "HP-MID2")
        join_by_code(self.outsider, "HP-MID2")

        self.group.refresh_from_db()
        self.assertEqual(self.group.current_usage, 1)
        self.assertEqual(AssessmentEnrollment.objects.count(), 1)

    def test_group_member_is_already_in_and_takes_no_seat(self):
        self.make_assessment(starts_in=30)

        join_by_code(self.member, "HP-MID2")

        self.group.refresh_from_db()
        self.assertEqual(self.group.current_usage, 0)
        self.assertEqual(AssessmentEnrollment.objects.count(), 0)

    def test_student_can_join_while_the_window_runs(self):
        assessment = self.make_assessment()

        self.assertEqual(join_by_code(self.outsider, "HP-MID2"), assessment)

    def assertRefused(self, user, code, refusal):
        with self.assertRaises(JoinRefused) as raised:
            join_by_code(user, code)
        self.assertEqual(raised.exception.refusal, refusal)
        self.assertEqual(AssessmentEnrollment.objects.count(), 0)

    def test_unknown_code_and_plain_group_code_are_refused_alike(self):
        AccessCodeGroup.objects.create(access_code="PLAIN", max_capacity=5)

        self.assertRefused(self.outsider, "NOPE", JoinRefusal.NO_ASSESSMENT)
        self.assertRefused(self.outsider, "PLAIN", JoinRefusal.NO_ASSESSMENT)

    def test_switched_off_assessment_cannot_be_joined(self):
        self.make_assessment(starts_in=30, is_active=False)

        self.assertRefused(self.outsider, "HP-MID2", JoinRefusal.NO_ASSESSMENT)

    def test_ended_assessment_cannot_be_joined(self):
        self.make_assessment(starts_in=-120, lasts=60)

        self.assertRefused(self.outsider, "HP-MID2", JoinRefusal.ENDED)

    def test_owner_cannot_join_their_own_assessment(self):
        self.make_assessment(starts_in=30)

        self.assertRefused(self.owner, "HP-MID2", JoinRefusal.OWNER)

    def test_full_group_refuses_new_students(self):
        self.make_assessment(starts_in=30)
        AccessCodeGroup.objects.filter(pk=self.group.pk).update(
            current_usage=self.group.max_capacity
        )

        self.assertRefused(self.outsider, "HP-MID2", JoinRefusal.UNAVAILABLE)
