"""Contract section 7: every vector of spec/webhook_vectors.json, plus the client wrapper."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict

from _helpers import FakeTransport, load_spec_json, make_client

from shop2topup import Shop2TopupError, WebhookEvent, verify_webhook
from shop2topup._util import parse_datetime

VECTORS = load_spec_json("webhook_vectors.json")


def run_vector(vector: Dict[str, Any]) -> WebhookEvent:
    secret = vector["useSecret"] if "useSecret" in vector else VECTORS["secret"]
    return verify_webhook(
        vector["body"].encode("utf-8"),
        vector["signature"],
        secret=secret,
        tolerance=vector["tolerance"],
        now=parse_datetime(vector["now"]),
    )


class WebhookVectorTests(unittest.TestCase):
    def test_every_vector(self) -> None:
        self.assertGreaterEqual(len(VECTORS["vectors"]), 17)
        for vector in VECTORS["vectors"]:
            with self.subTest(vector["name"]):
                if vector["expect"] == "ok":
                    event = run_vector(vector)
                    self.check_event(event, vector.get("expectEvent") or {})
                else:
                    with self.assertRaises(Shop2TopupError) as ctx:
                        run_vector(vector)
                    self.assertEqual(ctx.exception.code, vector["expect"])
                    self.assertEqual(ctx.exception.action, "FIX_INPUT")
                    self.assertFalse(ctx.exception.retryable)

    def check_event(self, event: WebhookEvent, expect: Dict[str, Any]) -> None:
        self.assertIsInstance(event.sent_at, datetime)
        self.assertEqual(event.sent_at.tzinfo, timezone.utc)
        if "type" in expect:
            self.assertEqual(event.type, expect["type"])
        if "order" in expect and expect["order"] is None:
            self.assertIsNone(event.order)
        if "messageStartsWith" in expect:
            self.assertTrue((event.message or "").startswith(expect["messageStartsWith"]))
        if "orderId" in expect:
            assert event.order is not None
            order = event.order
            self.assertEqual(order.id, expect["orderId"])
            self.assertEqual(order.status, expect["status"])
            self.assertIsInstance(order.charged, Decimal)
            self.assertEqual(str(order.charged), expect["charged"])
            self.assertEqual(len(order.codes), expect["codes"])
            if "summary" in expect:
                assert order.summary is not None
                s = order.summary
                self.assertEqual({"total": s.total, "completed": s.completed, "pending": s.pending, "refunded": s.refunded},
                                 expect["summary"])
            if "playerName" in expect:
                self.assertEqual(order.player_name, expect["playerName"])
            if "firstCode" in expect:
                self.assertEqual(order.codes[0].code, expect["firstCode"])

    def test_body_types_and_raw_payload(self) -> None:
        vector = VECTORS["vectors"][0]
        for body in (vector["body"], vector["body"].encode(), bytearray(vector["body"].encode()),
                     memoryview(vector["body"].encode())):
            event = verify_webhook(body, vector["signature"], secret=VECTORS["secret"], now=parse_datetime(vector["now"]))
            self.assertEqual(event.raw["event"], "order.completed")

    def test_default_now_is_real_time(self) -> None:
        vector = VECTORS["vectors"][0]
        with self.assertRaises(Shop2TopupError) as ctx:  # a 2026-12-02 message is not "now" forever
            verify_webhook(vector["body"], vector["signature"], secret=VECTORS["secret"], now=datetime(2030, 1, 1))
        self.assertEqual(ctx.exception.code, "WEBHOOK_TIMESTAMP_TOO_OLD")


class WebhookInputTests(unittest.TestCase):
    def test_parsed_body_is_refused_as_signature_invalid(self) -> None:
        vector = VECTORS["vectors"][0]
        parsed = json.loads(vector["body"])
        for body in (parsed, [parsed]):
            with self.assertRaises(Shop2TopupError) as ctx:
                verify_webhook(body, vector["signature"], secret=VECTORS["secret"], now=parse_datetime(vector["now"]))  # type: ignore[arg-type]
            self.assertEqual(ctx.exception.code, "WEBHOOK_SIGNATURE_INVALID")

    def test_one_element_header_list_is_accepted(self) -> None:
        vector = VECTORS["vectors"][0]
        event = verify_webhook(vector["body"], [vector["signature"]], secret=VECTORS["secret"],
                               now=parse_datetime(vector["now"]))
        self.assertEqual(event.type, "order.completed")
        with self.assertRaises(Shop2TopupError):
            verify_webhook(vector["body"], [vector["signature"], vector["signature"]], secret=VECTORS["secret"],
                           now=parse_datetime(vector["now"]))

    def test_timestamp_needs_time_and_zone(self) -> None:
        import hashlib
        import hmac

        for stamp in ("2026-12-02", "2026-12-02T10:00:00"):
            body = json.dumps({"event": "webhook.test", "timestamp": stamp, "data": {}}).encode()
            sig = "sha256=" + hmac.new(VECTORS["secret"].encode(), body, hashlib.sha256).hexdigest()
            with self.assertRaises(Shop2TopupError) as ctx:
                verify_webhook(body, sig, secret=VECTORS["secret"], tolerance=0)
            self.assertEqual(ctx.exception.code, "WEBHOOK_PAYLOAD_INVALID")


class ClientWebhookTests(unittest.TestCase):
    def test_client_clock_is_the_default_now(self) -> None:
        vector = VECTORS["vectors"][0]
        client, clock = make_client(FakeTransport(), webhook_secret=VECTORS["secret"])
        clock.now = parse_datetime(vector["now"]).timestamp()  # type: ignore[union-attr]
        self.assertEqual(client.webhooks.verify(vector["body"], vector["signature"]).type, "order.completed")
        clock.now += 3600
        with self.assertRaises(Shop2TopupError) as ctx:
            client.webhooks.verify(vector["body"], vector["signature"])
        self.assertEqual(ctx.exception.code, "WEBHOOK_TIMESTAMP_TOO_OLD")

    def test_client_secret_is_the_default_and_argument_wins(self) -> None:
        vector = VECTORS["vectors"][0]
        now = parse_datetime(vector["now"])
        client, _ = make_client(FakeTransport(), webhook_secret=VECTORS["secret"])
        event = client.webhooks.verify(vector["body"].encode(), vector["signature"], now=now)
        self.assertEqual(event.type, "order.completed")
        with self.assertRaises(Shop2TopupError) as ctx:
            client.webhooks.verify(vector["body"].encode(), vector["signature"], secret="0" * 64, now=now)
        self.assertEqual(ctx.exception.code, "WEBHOOK_SIGNATURE_INVALID")
        bare, _ = make_client(FakeTransport())
        with self.assertRaises(Shop2TopupError) as ctx2:
            bare.webhooks.verify(vector["body"].encode(), vector["signature"], now=now)
        self.assertEqual(ctx2.exception.code, "WEBHOOK_SECRET_MISSING")


if __name__ == "__main__":
    unittest.main()
