"""
The same separation and session tests, on DynamoDB.

By default DynamoDB is simulated. To run against your AWS account instead, in a
temporary table that is deleted afterwards:

    STORAGE_TEST_AWS=1 ./venv/bin/python -m unittest discover -s tests -p test_cloud_storage.py -v
"""
import os
import secrets
import unittest

import boto3
from moto import mock_aws

import config
import test_isolation as local
from agent.context import user_context
from storage import user_store
from storage.dynamo import DynamoStorage

LIVE = os.environ.get("STORAGE_TEST_AWS") == "1"
REGION = config.get("storage", "region")
TABLE = f"stock-researcher-test-{secrets.token_hex(3)}"
KEY = os.urandom(32)

_mock = None
_table = None


def simulated_storage(table_name):
    """A DynamoStorage on a new simulated table. Call inside mock_aws()."""
    session = boto3.session.Session(
        aws_access_key_id="test", aws_secret_access_key="test", region_name=REGION)
    table = session.resource("dynamodb").create_table(
        TableName=table_name,
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("pk", "sk")],
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        BillingMode="PAY_PER_REQUEST",
    )
    return DynamoStorage(table, KEY)


def setUpModule():
    global _mock, _table
    if not LIVE:
        _mock = mock_aws()
        _mock.start()
        session = boto3.session.Session(
            aws_access_key_id="test", aws_secret_access_key="test", region_name=REGION)
    else:
        session = boto3.session.Session(region_name=REGION)
    _table = session.resource("dynamodb").create_table(
        TableName=TABLE,
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("pk", "sk")],
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        BillingMode="PAY_PER_REQUEST",
    )
    _table.wait_until_exists()


def tearDownModule():
    _table.delete()
    if _mock:
        _mock.stop()


def _empty_table():
    for item in _table.scan(ConsistentRead=True)["Items"]:
        _table.delete_item(Key={"pk": item["pk"], "sk": item["sk"]})


class OnDynamo:
    def make_backend(self):
        _empty_table()
        return DynamoStorage(_table, KEY)


class CloudIsolationTest(OnDynamo, local.IsolationTest):
    pass


class CloudSessionTest(OnDynamo, local.SessionTest):
    pass


class DynamoTest(OnDynamo, local.TempMemory):
    def item(self, user, name):
        return _table.get_item(Key={"pk": f"USER#{user}", "sk": name}, ConsistentRead=True)["Item"]

    def test_values_are_encrypted_and_tied_to_their_owner(self):
        with user_context(local.ALICE):
            user_store().write_json("secret.json", {"refresh_token": "very-secret-token"})
        item = self.item(local.ALICE, "secret.json")
        self.assertNotIn(b"very-secret-token", bytes(item["body"]))
        # Even with write access to the table, moving it to another user fails.
        _table.put_item(Item={**item, "pk": f"USER#{local.BOB}"})
        with user_context(local.BOB), self.assertRaises(Exception):
            user_store().read_json("secret.json")

    def test_events_keep_order_and_lists_stay_shallow(self):
        with user_context(local.ALICE):
            store = user_store()
            for i in range(5):
                store.append_event("history/log.jsonl", {"i": i})
            self.assertEqual([e["i"] for e in store.read_events("history/log.jsonl", 2)], [3, 4])
            self.assertEqual(len(store.read_events("history/log.jsonl")), 5)
            store.write_text("r/a.md", "a")
            store.write_text("r/deeper/b.md", "b")
            self.assertEqual(store.list_names("r"), ["r/a.md"])
            store.delete("history/log.jsonl")
            self.assertEqual(store.read_events("history/log.jsonl"), [])

    def test_a_record_with_expires_at_is_saved_without_update_item(self):
        with user_context(local.ALICE):
            user_store().write_json("orders/abcd.json", {"id": "abcd", "expires_at": 2000000000})
            self.assertEqual(user_store().read_json("orders/abcd.json")["id"], "abcd")
        item = _table.get_item(Key={"pk": f"USER#{local.ALICE}", "sk": "orders/abcd.json"})["Item"]
        self.assertEqual(int(item["expires_at"]), 2000000000)

    def test_lock_is_exclusive_and_released(self):
        with user_context(local.ALICE):
            store = user_store()
            with store.lock("job"):
                with self.assertRaises(Exception):
                    _table.put_item(
                        Item={"pk": f"USER#{local.ALICE}", "sk": "lock#job"},
                        ConditionExpression="attribute_not_exists(pk)",
                    )
            with store.lock("job"):
                pass


if __name__ == "__main__":
    unittest.main()
