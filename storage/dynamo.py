"""
DynamoDB, for the deployed bot.

One table. The partition key is the user, the sort key is the storage name, so a
query can only ever return one user's items. Every value is compressed and
encrypted, and tied to its key: copied to another user's item, it will not open.
"""
import base64
import hashlib
import json
import os
import secrets
import threading
import time
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from storage.base import check_user_id, split_name

NONCE_BYTES = 12
# Longer than any request made while holding a lock.
LOCK_SECONDS = 60
LOCK_WAIT_SECONDS = 70


class DynamoStorage:
    def __init__(self, table, key):
        """`table` is a boto3 Table resource; `key` is 32 bytes."""
        self.table = table
        # boto3 table objects are not safe to share between threads.
        self._io = threading.RLock()
        self._cipher = AESGCM(key)

    @classmethod
    def from_aws(cls, table_name, region, key_parameter):
        import boto3

        session = boto3.session.Session(region_name=region)
        value = session.client("ssm").get_parameter(Name=key_parameter, WithDecryption=True)
        key = base64.b64decode(value["Parameter"]["Value"])
        return cls(session.resource("dynamodb").Table(table_name), key)

    # ----- keys and encryption -----

    def _key(self, user_id, name):
        check_user_id(user_id)
        split_name(name)
        return {"pk": f"USER#{user_id}", "sk": name}

    def _seal(self, key, text):
        nonce = os.urandom(NONCE_BYTES)
        bound_to = f"{key['pk']}|{key['sk']}".encode()
        return nonce + self._cipher.encrypt(nonce, zlib.compress(text.encode()), bound_to)

    def _open(self, item):
        blob = bytes(item["body"])
        bound_to = f"{item['pk']}|{item['sk']}".encode()
        plain = self._cipher.decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], bound_to)
        return zlib.decompress(plain).decode()

    def _query(self, pk, prefix, newest_first=False, limit=None):
        from boto3.dynamodb.conditions import Key

        args = {
            "KeyConditionExpression": Key("pk").eq(pk) & Key("sk").begins_with(prefix),
            "ScanIndexForward": not newest_first,
            "ConsistentRead": True,
        }
        items = []
        while True:
            if limit is not None:
                args["Limit"] = limit - len(items)
            with self._io:
                page = self.table.query(**args)
            items.extend(page["Items"])
            start = page.get("LastEvaluatedKey")
            if not start or (limit is not None and len(items) >= limit):
                return items
            args["ExclusiveStartKey"] = start

    def _get(self, key):
        with self._io:
            return self.table.get_item(Key=key, ConsistentRead=True).get("Item")

    def _put(self, key, text):
        body = self._seal(key, text)
        with self._io:
            self.table.put_item(Item={**key, "body": body})

    # ----- values -----

    def read_text(self, user_id, name, default=None):
        item = self._get(self._key(user_id, name))
        return default if item is None else self._open(item)

    def write_text(self, user_id, name, text):
        key = self._key(user_id, name)
        self._put(key, text)

    def read_json(self, user_id, name, default=None):
        text = self.read_text(user_id, name)
        return default if text is None else json.loads(text)

    def write_json(self, user_id, name, data):
        self.write_text(user_id, name, json.dumps(data, default=str))
        self._expire_with(user_id, name, data)

    def _expire_with(self, user_id, name, data):
        """Order cards carry expires_at; the table deletes them after that."""
        if not isinstance(data, dict) or "expires_at" not in data:
            return
        key = self._key(user_id, name)
        with self._io:
            self.table.update_item(
                Key=key,
                UpdateExpression="SET expires_at = :exp",
                ExpressionAttributeValues={":exp": int(data["expires_at"])},
            )

    def compare_and_write(self, user_id, name, expected, data):
        key = self._key(user_id, name)
        item = self._get(key)
        if item is None or json.loads(self._open(item)) != expected:
            return False
        body = self._seal(key, json.dumps(data, default=str))
        extra = {}
        if isinstance(data, dict) and "expires_at" in data:
            extra = {
                "UpdateExpression": "SET expires_at = :exp",
                "ExpressionAttributeValues": {":old": item["body"], ":exp": int(data["expires_at"])},
            }
        try:
            with self._io:
                if extra:
                    self.table.update_item(
                        Key=key,
                        UpdateExpression="SET body = :body, expires_at = :exp",
                        ConditionExpression="body = :old",
                        ExpressionAttributeValues={
                            ":body": body, ":old": item["body"], ":exp": int(data["expires_at"]),
                        },
                    )
                else:
                    self.table.put_item(
                        Item={**key, "body": body},
                        ConditionExpression="body = :old",
                        ExpressionAttributeValues={":old": item["body"]},
                    )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def exists(self, user_id, name):
        return self._get(self._key(user_id, name)) is not None

    def delete(self, user_id, name):
        key = self._key(user_id, name)
        items = self._query(key["pk"], f"{name}#")
        with self._io:
            self.table.delete_item(Key=key)
            for item in items:
                self.table.delete_item(Key={"pk": item["pk"], "sk": item["sk"]})

    def list_names(self, user_id, prefix):
        pk = self._key(user_id, prefix)["pk"]
        start = f"{prefix}/"
        return [
            item["sk"] for item in self._query(pk, start)
            if "/" not in item["sk"][len(start):] and "#" not in item["sk"]
        ]

    # ----- events: one item each, ordered by time -----

    def append_event(self, user_id, name, event):
        """Ordered by the event's own "ts", so writing the same event again changes nothing."""
        key = self._key(user_id, name)
        text = json.dumps(event, default=str)
        stamp = event.get("ts") or datetime.now(timezone.utc).isoformat(timespec="microseconds")
        key["sk"] = f"{name}#{stamp}#{hashlib.sha256(text.encode()).hexdigest()[:8]}"
        self._put(key, text)

    def read_events(self, user_id, name, limit=None):
        """The newest `limit` events, oldest first; all of them when None."""
        pk = self._key(user_id, name)["pk"]
        if limit is not None:
            limit = max(1, int(limit))
        items = self._query(pk, f"{name}#", newest_first=True, limit=limit)
        return [json.loads(self._open(item)) for item in reversed(items)]

    # ----- claims and locks -----

    def claim(self, user_id, name, seconds):
        """The database deletes old claims itself (`expires_at`)."""
        key = self._key(user_id, name)
        key["sk"] = f"claim#{name}"
        now = int(time.time())
        try:
            with self._io:
                self.table.put_item(
                    Item={**key, "expires_at": now + int(seconds)},
                    ConditionExpression="attribute_not_exists(pk) OR expires_at < :now",
                    ExpressionAttributeValues={":now": now},
                )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def release(self, user_id, name):
        key = self._key(user_id, name)
        key["sk"] = f"claim#{name}"
        with self._io:
            self.table.delete_item(Key=key)

    @contextmanager
    def lock(self, user_id, name):
        """Only one holder at a time. A crashed holder's lock expires."""
        key = self._key(user_id, name)
        key["sk"] = f"lock#{name}"
        owner = secrets.token_hex(8)
        failed = self.table.meta.client.exceptions.ConditionalCheckFailedException
        deadline = time.time() + LOCK_WAIT_SECONDS
        while True:
            now = int(time.time())
            try:
                self.table.put_item(
                    Item={**key, "owner": owner, "expires_at": now + LOCK_SECONDS},
                    ConditionExpression="attribute_not_exists(pk) OR expires_at < :now",
                    ExpressionAttributeValues={":now": now},
                )
                break
            except failed:
                if time.time() > deadline:
                    raise TimeoutError(f"could not lock {name}")
                time.sleep(0.5)
        try:
            yield
        finally:
            try:
                self.table.delete_item(
                    Key=key,
                    ConditionExpression="#owner = :owner",
                    ExpressionAttributeNames={"#owner": "owner"},
                    ExpressionAttributeValues={":owner": owner},
                )
            except failed:
                pass  # expired and taken over by someone else
