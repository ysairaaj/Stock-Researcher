"""
Morning delivery: when to send, and that a repeat does not send twice.
No network, AWS or model is used.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import jobs.morning as morning
import test_isolation as local
from agent.context import user_context
from agent.memory_engine import load_conversation
from storage import user_store

IST = ZoneInfo("Asia/Kolkata")
FRIDAY = datetime(2027, 1, 1, 7, 30, tzinfo=IST)
SUNDAY = datetime(2027, 1, 3, 7, 30, tzinfo=IST)


class MorningTest(local.TempMemory):
    def deliver(self, when, reports=None, send=None):
        sent = []
        reports = reports or {local.ALICE: {"text": "Portfolio $10"}, local.BOB: {"text": "Portfolio $20"}}

        def deliver_one(user_id, text):
            sent.append((user_id, text))
            if send:
                send(user_id, text)

        with mock.patch.object(morning, "run_daily", return_value=reports):
            outcome = morning.deliver([local.ALICE, local.BOB], deliver_one, when=when)
        return outcome, sent

    def test_friday_sends_once_and_adds_the_summary_to_the_chat(self):
        outcome, sent = self.deliver(FRIDAY)
        self.assertEqual(outcome, {local.ALICE: "sent", local.BOB: "sent"})
        self.assertEqual(sent, [(local.ALICE, "Portfolio $10"), (local.BOB, "Portfolio $20")])
        with user_context(local.ALICE):
            self.assertEqual(load_conversation()[-1]["content"], "Portfolio $10")
            self.assertEqual(user_store().read_json(morning.SENT_FILE)["day"], "2027-01-01")

        outcome, sent = self.deliver(FRIDAY)
        self.assertEqual(outcome, {local.ALICE: "skipped", local.BOB: "skipped"})
        self.assertEqual(sent, [])

    def test_sunday_refreshes_without_messaging(self):
        outcome, sent = self.deliver(SUNDAY)
        self.assertEqual(outcome, {local.ALICE: "refreshed", local.BOB: "refreshed"})
        self.assertEqual(sent, [])
        with user_context(local.ALICE):
            self.assertEqual(load_conversation(), [])

    def test_a_failed_user_gets_a_notice_and_the_other_still_gets_a_summary(self):
        outcome, sent = self.deliver(FRIDAY, reports={
            local.ALICE: {"error": "boom"},
            local.BOB: {"text": "Portfolio $20"},
        })
        self.assertEqual(outcome[local.ALICE], "failed")
        self.assertEqual(outcome[local.BOB], "sent")
        self.assertEqual(sent[0], (local.ALICE, morning.NOTICE))
        self.assertNotIn("boom", sent[0][1])
        with user_context(local.ALICE):
            self.assertEqual(load_conversation(), [])

    def test_a_failed_send_can_be_retried_the_same_day(self):
        def fail(user_id, text):
            if user_id == local.ALICE:
                raise RuntimeError("discord down")

        outcome, sent = self.deliver(FRIDAY, send=fail)
        self.assertEqual(outcome[local.ALICE], "failed")
        self.assertEqual(outcome[local.BOB], "sent")
        with user_context(local.ALICE):
            self.assertIsNone(user_store().read_json(morning.SENT_FILE))

        outcome, sent = self.deliver(FRIDAY)
        self.assertEqual(outcome[local.ALICE], "sent")
        self.assertEqual(sent, [(local.ALICE, "Portfolio $10")])


if __name__ == "__main__":
    unittest.main()
