"""The way of a report from the browser's socket to the tool that waits for it."""

import asyncio
from unittest.mock import patch

from django.test import SimpleTestCase

from artifacts.constants import MAX_REPORT_ERROR_CHARS
from artifacts.services import reports
from artifacts.services.reports import Report, deliver_report, expect_report


class ReportTests(SimpleTestCase):
    def tearDown(self):
        self.assertFalse(reports._expected)

    async def test_an_answer_before_the_wait_is_not_missed(self):
        with expect_report(7) as wait_for_report:
            deliver_report(7, None)

            self.assertEqual(await wait_for_report(), Report(error=None))

    async def test_an_answer_ends_the_wait(self):
        with expect_report(7) as wait_for_report:
            waiting = asyncio.create_task(wait_for_report())
            await asyncio.sleep(0)
            self.assertFalse(waiting.done())
            deliver_report(8, "rows is not defined")
            deliver_report(7, "bars is not defined")

            self.assertEqual(await waiting, Report(error="bars is not defined"))

    async def test_only_the_first_answer_counts(self):
        with expect_report(7) as wait_for_report:
            deliver_report(7, None)
            deliver_report(7, "Nothing was drawn.")

            self.assertEqual(await wait_for_report(), Report(error=None))

    async def test_everyone_who_waits_for_a_version_gets_the_answer(self):
        with expect_report(7) as wait_for_report:
            with expect_report(7) as wait_for_report_too:
                deliver_report(7, None)

                self.assertEqual(await wait_for_report_too(), Report(error=None))
            self.assertEqual(await wait_for_report(), Report(error=None))

    async def test_an_error_without_a_text_is_still_an_error(self):
        with expect_report(7) as wait_for_report:
            deliver_report(7, "")

            self.assertTrue((await wait_for_report()).error)

    async def test_a_long_error_is_cut(self):
        with expect_report(7) as wait_for_report:
            deliver_report(7, "x" * (MAX_REPORT_ERROR_CHARS + 1))

            report = await wait_for_report()

        self.assertEqual(report.error, "x" * MAX_REPORT_ERROR_CHARS)

    @patch.object(reports, "REPORT_TIMEOUT_SECONDS", 0)
    async def test_no_answer_in_time_is_none_and_a_late_one_is_ignored(self):
        with expect_report(7) as wait_for_report:
            self.assertIsNone(await wait_for_report())

        deliver_report(7, None)

    async def test_a_cancelled_turn_leaves_nothing_behind(self):
        async def tool():
            with expect_report(7) as wait_for_report:
                await wait_for_report()

        turn = asyncio.create_task(tool())
        await asyncio.sleep(0)
        self.assertTrue(reports._expected)
        turn.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await turn
