"""
The Discord bot: signatures, who is let in, replies and limits. No network, AWS
or model is used.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import json
import os
import time
import unittest
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import discord_bot.front as front
import discord_bot.reply as reply_module
import discord_bot.worker as worker
import test_isolation as local
from agent.context import user_context
from storage import user_store

PRIVATE = Ed25519PrivateKey.generate()
PUBLIC_HEX = PRIVATE.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
ALICE, BOB = local.ALICE, local.BOB


def interaction(user=ALICE, kind=2, id="100", **data):
    return {"id": id, "type": kind, "application_id": "app", "token": "tok", "user": {"id": user}, "data": data}


def signed(payload, at=None):
    body = json.dumps(payload)
    timestamp = str(int(time.time() if at is None else at))
    return {"body": body, "timestamp": timestamp, "signature": PRIVATE.sign((timestamp + body).encode()).hex()}


def command(name, user=ALICE, id="100", **options):
    return interaction(user, id=id, name=name, options=[{"name": k, "value": v} for k, v in options.items()])


class FakeReply:
    def __init__(self, *args):
        self.sent = []

    def edit(self, content, components=None, file=None):
        self.sent.append((content, components, file))

    add = edit

    def add_image(self, png, name="chart.png"):
        self.sent.append((name, None, (name, png)))

    def answer(self, text, components=None):
        self.sent.append((text, components, None))

    @property
    def text(self):
        return self.sent[-1][0]


class WithKey(unittest.TestCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"DISCORD_PUBLIC_KEY": PUBLIC_HEX})
        patch.start()
        self.addCleanup(patch.stop)


class FrontTest(WithKey):
    def call(self, payload, approved=(ALICE,), tamper=False, at=None):
        request = signed(payload, at)
        event = {"body": request["body"] + (" " if tamper else ""), "headers": {
            "X-Signature-Ed25519": request["signature"], "X-Signature-Timestamp": request["timestamp"]}}
        self.started = []

        class Lambda:
            def invoke(_, **kwargs):
                self.started.append(json.loads(kwargs["Payload"]))

        with mock.patch.dict(os.environ, {"WORKER_FUNCTION": "w"}), \
             mock.patch("boto3.client", return_value=Lambda()), \
             mock.patch.object(front, "_is_approved", lambda user: user in approved):
            result = front.handler(event, None)
        return result["statusCode"], json.loads(result["body"])

    def test_only_discords_recent_unaltered_requests_are_accepted(self):
        self.assertEqual(self.call({"type": 1}), (200, {"type": 1}))
        self.assertEqual(self.call({"type": 1}, tamper=True)[0], 401)
        self.assertEqual(self.call({"type": 1}, at=time.time() - 3600)[0], 401)

    def test_command_is_deferred_and_passed_on_as_signed(self):
        status, body = self.call(command("ask", question="hi"))
        self.assertEqual(body, {"type": 5})
        self.assertEqual(json.loads(self.started[0]["body"])["data"]["name"], "ask")
        self.assertTrue(self.started[0]["signature"])

    def test_strangers_and_servers_are_refused(self):
        _, body = self.call(command("ask", user=BOB))
        self.assertIn(BOB, body["data"]["content"])
        _, body = self.call({**command("ask"), "guild_id": "5"})
        self.assertIn("direct messages", body["data"]["content"])
        self.assertEqual(self.started, [])

    def test_buttons_open_popups_without_the_worker(self):
        _, body = self.call(interaction(kind=3, custom_id="reply"))
        self.assertEqual((body["type"], body["data"]["custom_id"]), (9, "ask_modal"))
        self.assertEqual(self.started, [])
        _, body = self.call(interaction(kind=3, custom_id="token_paste"))
        self.assertEqual((body["type"], body["data"]["custom_id"]), (9, "token_modal"))
        self.assertEqual(self.started, [])

    def test_token_command_is_deferred_so_the_worker_can_show_the_page(self):
        status, body = self.call(command("token"))
        self.assertEqual(body, {"type": 5})
        self.assertEqual(json.loads(self.started[0]["body"])["data"]["name"], "token")

    def test_edit_opens_a_popup_even_when_the_price_has_a_dot(self):
        _, body = self.call(interaction(kind=3, custom_id="edit|abcd|1|q|1.0|10.5"))
        self.assertEqual(body["type"], 9)
        self.assertEqual(body["data"]["custom_id"], "edit_modal.abcd.1")
        fields = [row["component"] for row in body["data"]["components"]]
        self.assertEqual([f["value"] for f in fields], ["1.0", "10.5"])
        self.assertEqual(self.started, [])

    def test_card_buttons_update_the_same_message(self):
        _, body = self.call(interaction(kind=3, custom_id="review.abcd.1"))
        self.assertEqual(body, {"type": 6})
        self.assertEqual(len(self.started), 1)
        _, body = self.call(interaction(kind=5, id="101", custom_id="edit_modal.abcd.1"))
        self.assertEqual(body, {"type": 6})


class WorkerTest(WithKey, local.TempMemory):
    def send(self, payload, approved=(ALICE, BOB), answer=lambda q, **k: f"answer to {q}", **kwargs):
        reply = FakeReply()
        with mock.patch.object(worker, "run_agent", answer):
            worker.handle(signed(payload, **kwargs), set(approved), make_reply=lambda *a: reply)
        return reply

    def test_ask_answers_with_a_reply_button_and_counts_it(self):
        reply = self.send(command("ask", question="how is AAPL?"))
        self.assertIn("answer to how is AAPL?", reply.sent[0][0])
        self.assertEqual(reply.sent[0][1][0]["components"][0]["custom_id"], "reply")
        self.assertIn("Questions today: 1 of 20", self.send(command("status", id="101")).text)
        self.assertIn("Questions today: 0 of 20", self.send(command("status", user=BOB, id="102")).text)

    def test_the_reply_popup_continues_the_conversation(self):
        popup = interaction(kind=5, custom_id="ask_modal", components=[
            {"type": 18, "component": {"type": 4, "custom_id": "question", "value": "and MSFT?"}}])
        self.assertIn("answer to and MSFT?", self.send(popup).text)

    def test_forged_unapproved_and_repeated_requests_do_nothing(self):
        request = signed(command("ask", question="x"))
        request["body"] = request["body"].replace(ALICE, BOB)
        with mock.patch.object(worker, "run_agent") as run:
            worker.handle(request, {ALICE, BOB}, make_reply=FakeReply)
        run.assert_not_called()
        self.assertEqual(self.send(command("ask", question="x"), approved=(BOB,)).sent, [])
        self.assertEqual(self.send(command("ask", question="x"), at=time.time() - 3600).sent, [])
        self.assertTrue(self.send(command("ask", question="x")).sent)
        self.assertEqual(self.send(command("ask", question="x")).sent, [])

    def test_daily_limit_research_weight_and_failures(self):
        with user_context(ALICE):
            user_store().write_json("preferences.json", {"daily_questions": 6})

        def broken(question, **kwargs):
            raise RuntimeError("secret detail")

        with self.assertLogs("worker", "ERROR"):
            failed = self.send(command("ask", id="1", question="x"), answer=broken)
        self.assertIn("Something went wrong", failed.text)
        self.assertNotIn("secret detail", failed.text)
        self.assertIn("answer to", self.send(command("research", id="2")).text)  # costs 5
        self.assertIn("answer to", self.send(command("ask", id="3", question="x")).text)
        self.assertIn("limit (6 of 6)", self.send(command("ask", id="4", question="x")).text)

    def test_one_question_at_a_time(self):
        with user_context(ALICE):
            user_store().claim("busy", 60)
        self.assertIn("still working", self.send(command("ask", question="x")).text)

    def test_spend_command_shows_the_month_totals(self):
        with mock.patch("tools.spend.format_spend", return_value="Spend for 2027-01\nTotal: $1.75"):
            reply = self.send(command("spend"))
        self.assertIn("Total: $1.75", reply.text)

    def test_token_command_opens_the_page_and_asks_for_a_paste(self):
        reply = self.send(command("token"))
        self.assertIn("Open token page", reply.text)
        self.assertIn("Paste token", reply.text)
        buttons = reply.sent[-1][1][0]["components"]
        self.assertEqual(buttons[0]["url"], worker.TOKEN_PAGE)
        self.assertEqual(buttons[1]["custom_id"], "token_paste")

    def test_settings_stay_within_the_ceiling(self):
        self.assertIn("at most", self.send(command("settings", id="1", max_order_usd=50000)).text)
        text = self.send(command("settings", id="2", max_order_usd=750, risk_percent=1)).text
        self.assertIn("Brokerage plan: A", text)
        self.assertIn("Order limit: $750", text)
        self.assertIn("Risk per trade: 1%", text)
        plan = self.send(command("settings", id="5", brokerage_plan="B")).text
        self.assertIn("Brokerage plan: B", plan)
        self.assertIn("Brokerage plan: B", self.send(command("settings", id="6")).text)
        self.assertIn("Order limit: $2,000", self.send(command("settings", user=BOB, id="3")).text)
        self.assertIn("Brokerage plan: A", self.send(command("settings", user=BOB, id="4")).text)

    def test_chart_command_attaches_one_ticker(self):
        with mock.patch("tools.chart.render_chart", return_value=b"png-bytes") as drawn:
            reply = self.send(command("chart", ticker="aapl"))
        drawn.assert_called_once_with("AAPL")
        self.assertIn("AAPL", reply.sent[0][0])
        self.assertEqual(reply.sent[-1][2][0], "AAPL.png")
        self.assertEqual(reply.sent[-1][2][1], b"png-bytes")

    def test_one_stock_ask_attaches_a_chart_and_research_does_not(self):
        def one_stock(question, **kwargs):
            import agent.agent_controller as controller
            controller._note_chart_tool("analyze_structure", {"ticker": "AAPL"}, {})
            return f"answer to {question}"

        def two_stocks(question, **kwargs):
            import agent.agent_controller as controller
            controller._note_chart_tool("analyze_structure", {"ticker": "AAPL"}, {})
            controller._note_chart_tool("analyze_structure", {"ticker": "MSFT"}, {})
            return f"answer to {question}"

        with mock.patch("tools.chart.render_chart", return_value=b"png-bytes") as drawn:
            asked = self.send(command("ask", id="10", question="how is AAPL?"), answer=one_stock)
            compared = self.send(command("ask", id="11", question="AAPL vs MSFT"), answer=two_stocks)
            researched = self.send(command("research", id="12"), answer=one_stock)
        self.assertEqual(asked.sent[-1][2][0], "AAPL.png")
        self.assertTrue(all(item[2] is None for item in compared.sent))
        self.assertTrue(all(item[2] is None for item in researched.sent))
        drawn.assert_called_once()


class ReplyTest(unittest.TestCase):
    def sent(self, text):
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, kwargs))
            return mock.Mock(status_code=200, ok=True)

        with mock.patch.object(reply_module.requests, "request", request):
            reply_module.Reply("app", "tok").answer(text, reply_module.reply_button())
        return calls

    def test_long_answers_are_split_with_the_button_last(self):
        calls = self.sent("word " * 900)
        self.assertEqual([c[0] for c in calls], ["PATCH", "POST", "POST"])
        self.assertTrue(all(len(c[1]["json"]["content"]) <= 2000 for c in calls))
        self.assertEqual([bool(c[1]["json"]["components"]) for c in calls], [False, False, True])

    def test_very_long_answers_are_attached(self):
        ((method, kwargs),) = self.sent("word " * 3000)
        self.assertIn("files[0]", kwargs["files"])
        self.assertLessEqual(len(json.loads(kwargs["data"]["payload_json"])["content"]), 2000)

    def test_a_png_is_attached_as_image_bytes(self):
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, kwargs))
            return mock.Mock(status_code=200, ok=True)

        with mock.patch.object(reply_module.requests, "request", request):
            reply_module.Reply("app", "tok").add_image(b"\x89PNG", "AAPL.png")
        name, body, kind = calls[0][1]["files"]["files[0]"]
        self.assertEqual((name, body, kind), ("AAPL.png", b"\x89PNG", "image/png"))


class CloudClaimTest(unittest.TestCase):
    def test_only_the_first_claim_wins_until_released_or_expired(self):
        from moto import mock_aws
        import test_cloud_storage as cloud

        with mock_aws():
            storage = cloud.simulated_storage("claims")
            self.assertTrue(storage.claim(ALICE, "busy", 60))
            self.assertFalse(storage.claim(ALICE, "busy", 60))
            self.assertTrue(storage.claim(BOB, "busy", 60))
            storage.release(ALICE, "busy")
            self.assertTrue(storage.claim(ALICE, "busy", 60))
            with mock.patch("storage.dynamo.time.time", return_value=time.time() + 120):
                self.assertTrue(storage.claim(ALICE, "busy", 60))


if __name__ == "__main__":
    unittest.main()
