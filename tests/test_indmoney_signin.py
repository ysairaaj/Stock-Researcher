"""
INDmoney sign-in and renewal. INDmoney itself is faked.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import json
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

import test_isolation as local
from agent.context import user_context
from brokers.indmoney import oauth
from storage import user_store
from tools.holdings_aggregator import CACHE_FILE, connect_broker, finish_broker_login


class Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self.ok = status, status < 400
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return dict(self._body)


class FakeIndmoney:
    """Rotates the refresh token on every renewal, as INDmoney does."""

    def __init__(self):
        self.renewals = 0
        self.valid_refresh = "refresh-0"
        self.fail = None

    def post(self, url, json=None, data=None, timeout=None):
        if url.endswith("/register"):
            return Reply(body={"client_id": "cid", "client_secret": "csecret"})
        assert data["client_secret"] == "csecret"
        if data["grant_type"] == "authorization_code":
            return Reply(body={"access_token": "access-0", "refresh_token": "refresh-0", "expires_in": 3600})
        if self.fail:
            return self.fail
        if data["refresh_token"] != self.valid_refresh:
            return Reply(400, {"error": "invalid_grant"})
        time.sleep(0.05)
        self.renewals += 1
        self.valid_refresh = f"refresh-{self.renewals}"
        return Reply(body={"access_token": f"access-{self.renewals}",
                           "refresh_token": self.valid_refresh, "expires_in": 3600})


class SignInTest(local.TempMemory):
    def setUp(self):
        super().setUp()
        self.server = FakeIndmoney()
        patch = mock.patch.object(oauth.requests, "post", self.server.post)
        patch.start()
        self.addCleanup(patch.stop)

    def sign_in(self, user):
        state = parse_qs(urlparse(oauth.start_login(user)).query)["state"][0]
        oauth.finish_login(user, f"{oauth.REDIRECT_URI}?code=abc&state={state}")

    def expire(self, user):
        data = user_store(user).read_json(oauth.TOKEN_FILE)
        data["expires_at"] = 0
        user_store(user).write_json(oauth.TOKEN_FILE, data)

    def test_sign_in_is_per_user(self):
        self.sign_in(local.ALICE)
        self.assertEqual(oauth.access_token(local.ALICE), "access-0")
        self.assertFalse(oauth.is_connected(local.BOB))
        with self.assertRaises(oauth.NotConnected):
            oauth.access_token(local.BOB)

    def test_another_users_or_old_link_is_refused(self):
        alice = parse_qs(urlparse(oauth.start_login(local.ALICE)).query)["state"][0]
        oauth.start_login(local.BOB)
        with self.assertRaisesRegex(ValueError, "different sign-in link"):
            oauth.finish_login(local.BOB, f"{oauth.REDIRECT_URI}?code=abc&state={alice}")
        self.assertFalse(oauth.is_connected(local.BOB))

    def test_renewal_saves_the_new_refresh_token(self):
        self.sign_in(local.ALICE)
        for expected in ("access-1", "access-2"):
            self.expire(local.ALICE)
            self.assertEqual(oauth.access_token(local.ALICE), expected)

    def test_simultaneous_requests_renew_only_once(self):
        self.sign_in(local.ALICE)
        self.expire(local.ALICE)
        results = []
        threads = [threading.Thread(target=lambda: results.append(oauth.access_token(local.ALICE)))
                   for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, ["access-1"] * 5)
        self.assertEqual(self.server.renewals, 1)

    def test_outage_keeps_the_sign_in_and_an_ended_grant_removes_it(self):
        self.sign_in(local.ALICE)
        self.expire(local.ALICE)
        self.server.fail = Reply(503)
        with self.assertRaisesRegex(RuntimeError, "try again"):
            oauth.access_token(local.ALICE)
        self.assertTrue(oauth.is_connected(local.ALICE))
        self.server.fail = Reply(400, {"error": "invalid_grant"})
        with self.assertRaises(oauth.NotConnected):
            oauth.access_token(local.ALICE)
        self.assertFalse(oauth.is_connected(local.ALICE))

    def test_signing_in_drops_cached_holdings_and_the_agent_cannot_sign_in(self):
        with mock.patch.dict("brokers.registry.BROKERS", {"indmoney": oauth_adapter()}), user_context(local.ALICE):
            self.assertIn("/connect", connect_broker()["brokers"]["indmoney"]["next_step"])
            user_store().write_json(CACHE_FILE, {"holdings": ["old account"]})
            state = parse_qs(urlparse(oauth.start_login(local.ALICE)).query)["state"][0]
            finish_broker_login(f"{oauth.REDIRECT_URI}?code=abc&state={state}")
            self.assertFalse(user_store().exists(CACHE_FILE))
            self.assertTrue(connect_broker()["brokers"]["indmoney"]["connected"])


def oauth_adapter():
    from brokers.indmoney.adapter import IndmoneyAdapter

    return IndmoneyAdapter


class CloudSignInTest(SignInTest):
    """Renewal again, with the DynamoDB lock."""

    def make_backend(self):
        import os

        import boto3
        from moto import mock_aws

        from storage.dynamo import DynamoStorage

        simulated = mock_aws()
        simulated.start()
        self.addCleanup(simulated.stop)
        session = boto3.session.Session(
            aws_access_key_id="test", aws_secret_access_key="test", region_name="ap-south-1")
        table = session.resource("dynamodb").create_table(
            TableName="signin-test",
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("pk", "sk")],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            BillingMode="PAY_PER_REQUEST",
        )
        return DynamoStorage(table, os.urandom(32))


if __name__ == "__main__":
    unittest.main()
