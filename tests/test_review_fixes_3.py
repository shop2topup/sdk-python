"""Second money review (2026-12-02), rulings 1, 3, 5 and 8 for Python."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import unittest
from decimal import Decimal
from typing import Any, Optional

from _helpers import API_KEY, Call, FakeClock, FakeTransport, fail, make_client, ok, order_json, raw

from shop2topup import AsyncShop2Topup, Shop2TopupError, verify_webhook

MY_ID = "01912345-6789-7abc-8def-0123456789ab"
# A configured webhook secret (>= 4 characters) that also occurs inside the order UUID.
SECRET_IN_ID = "7abc-8def"
HUGE = "1e9999999999999999999999"  # a JSON number Decimal cannot hold (InvalidOperation)
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def created(call: Call, **extra: Any) -> Any:
    return ok({"success": True, "data": order_json(order_id=call.json()["order_id"], **extra)}, status=201)


class AsyncFake:
    def __init__(self, sync: FakeTransport) -> None:
        self.sync = sync

    async def __call__(self, method: str, url: str, headers: Any, body: Optional[bytes], timeout: float) -> Any:
        await asyncio.sleep(0)
        return self.sync(method, url, headers, body, timeout)


def async_buy(t: FakeTransport, **kwargs: Any) -> Any:
    clock = FakeClock()

    async def fake_sleep(seconds: float) -> None:
        clock.sleep(seconds)

    async def go() -> Any:
        client = AsyncShop2Topup(API_KEY, base_url="https://api.test/endpoints/v1", transport=AsyncFake(t),
                                 clock=clock.clock, sleep=fake_sleep)
        async with client:
            return await client.orders.buy(**kwargs)

    return asyncio.run(go())


class Ruling1RedactionNeverAltersParsedBody(unittest.TestCase):
    """Fails if redaction runs on the body before parsing (the returned id would contain ****)."""

    def test_secret_inside_created_order_uuid_and_fields_is_kept(self) -> None:
        t = FakeTransport(lambda c: created(c, player_name="P-" + SECRET_IN_ID, subcategory_name="Pack " + SECRET_IN_ID))
        client, _ = make_client(t, webhook_secret=SECRET_IN_ID)
        order = client.orders.buy(order_id=MY_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertEqual(order.id, MY_ID)
        self.assertEqual(order.player_name, "P-" + SECRET_IN_ID)
        self.assertEqual(order.raw["subcategory_name"], "Pack " + SECRET_IN_ID)
        self.assertEqual(len(t.calls), 1)

    def test_async_buy_keeps_the_exact_order_id(self) -> None:
        t = FakeTransport(created)
        clock = FakeClock()

        async def fake_sleep(seconds: float) -> None:
            clock.sleep(seconds)

        async def go() -> Any:
            client = AsyncShop2Topup(API_KEY, base_url="https://api.test/endpoints/v1", transport=AsyncFake(t),
                                     clock=clock.clock, sleep=fake_sleep, webhook_secret=SECRET_IN_ID)
            async with client:
                return await client.orders.buy(order_id=MY_ID, pack_id=9, expected_price="1.000000", fields={})

        self.assertEqual(asyncio.run(go()).id, MY_ID)

    def test_get_and_account_keep_secret_looking_substrings(self) -> None:
        t = FakeTransport(ok(order_json(order_id=MY_ID)), ok(None, account={"email": SECRET_IN_ID + "@b.c", "wallet": "1.000000"}))
        client, _ = make_client(t, webhook_secret=SECRET_IN_ID)
        self.assertEqual(client.orders.get(MY_ID).id, MY_ID)
        self.assertEqual(client.account.get().email, SECRET_IN_ID + "@b.c")

    def test_error_body_echoing_the_secret_is_still_masked(self) -> None:
        t = FakeTransport(fail("INVALID_PARAMETER_FORMAT", 400, message="bad " + SECRET_IN_ID,
                               details={"field": "f-" + SECRET_IN_ID, "list": [SECRET_IN_ID]}))
        client, _ = make_client(t, max_retries=0, webhook_secret=SECRET_IN_ID)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.account.get()
        e = ctx.exception
        self.assertEqual(e.code, "INVALID_PARAMETER_FORMAT")
        text = "%s %s %s %r" % (e.message, e.details, json.dumps(e.raw, default=str), e)
        self.assertNotIn(SECRET_IN_ID, text)
        self.assertEqual(e.message, "bad ****")

    def test_shape_error_snippet_is_masked(self) -> None:
        t = FakeTransport(ok(None, account={"email": SECRET_IN_ID + "@b.c"}))
        client, _ = make_client(t, webhook_secret=SECRET_IN_ID)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.account.get()
        self.assertEqual(ctx.exception.code, "UNEXPECTED_RESPONSE")
        self.assertNotIn(SECRET_IN_ID, repr(ctx.exception.details))


class Ruling3DecimalInvalidOperation(unittest.TestCase):
    """Fails if decimal.InvalidOperation escapes json parsing (a bare exception without the order id)."""

    def _body(self, call: Call) -> Any:
        oid = call.json()["order_id"]
        text = '{"success":true,"data":{"success":true,"data":%s}}' % json.dumps(order_json(order_id=oid))
        assert text.endswith("}}}")
        return raw(201, text[:-3] + ',"extra":' + HUGE + "}}}")

    def test_buy_201_with_unholdable_number_is_unexpected_response_with_order_id(self) -> None:
        t = FakeTransport(self._body)
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(pack_id=9, expected_price="1.000000", fields={})
        err = ctx.exception
        self.assertEqual(err.code, "UNEXPECTED_RESPONSE")
        self.assertEqual(err.status, 201)
        self.assertTrue(err.order_may_exist)
        self.assertEqual(err.order_id, t.calls[0].json()["order_id"])
        self.assertEqual(len(t.calls), 1)

    def test_async_buy_same(self) -> None:
        t = FakeTransport(self._body)
        with self.assertRaises(Shop2TopupError) as ctx:
            async_buy(t, order_id=MY_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertEqual(ctx.exception.code, "UNEXPECTED_RESPONSE")
        self.assertTrue(ctx.exception.order_may_exist)
        self.assertEqual(ctx.exception.order_id, MY_ID)

    def test_get_with_unholdable_number_is_unexpected_response(self) -> None:
        t = FakeTransport(raw(200, '{"success":true,"data":{"order_id":"%s","status":"pending","x":%s}}' % (MY_ID, HUGE)))
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.get(MY_ID)
        self.assertEqual(ctx.exception.code, "UNEXPECTED_RESPONSE")


class Ruling5FieldErrorKeepsGeneratedId(unittest.TestCase):
    def test_bad_field_without_order_id_carries_the_generated_id(self) -> None:
        # fails if check_fields gets the caller's (absent) id instead of the generated one
        t = FakeTransport()
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(pack_id=9, expected_price="1.000000", fields={"player_id": ["a", "b"]})
        err = ctx.exception
        self.assertEqual(err.code, "INVALID_PARAMETER_FORMAT")
        self.assertEqual(err.details.get("field"), "player_id")
        self.assertIsNotNone(err.order_id)
        self.assertRegex(str(err.order_id), UUID_RE)
        self.assertFalse(err.order_may_exist)
        self.assertEqual(t.calls, [])

    def test_bad_field_with_caller_id_carries_it(self) -> None:
        t = FakeTransport()
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(order_id=MY_ID, pack_id=9, expected_price="1.000000", fields={"player_id": {"a": 1}})
        self.assertEqual(ctx.exception.order_id, MY_ID)


WH_SECRET = "whsec_test_ruling8"


def signed(body: str) -> Any:
    sig = "sha256=" + hmac.new(WH_SECRET.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return body, sig


class Ruling8WebhookDecimal(unittest.TestCase):
    def test_fractional_numbers_are_decimal_with_every_digit(self) -> None:
        # fails if the webhook payload goes through binary floats
        body, sig = signed('{"event":"order.completed","timestamp":"2026-12-02T10:00:00Z","data":'
                           '{"order_id":"%s","status":"completed","rate":0.12345678901234567890123,'
                           '"charged_amount":"0.950000"}}' % MY_ID)
        event = verify_webhook(body, sig, secret=WH_SECRET, tolerance=0)
        rate = event.raw["data"]["rate"]
        self.assertIsInstance(rate, Decimal)
        self.assertEqual(rate, Decimal("0.12345678901234567890123"))
        self.assertIsNotNone(event.order)

    def test_unholdable_number_is_payload_invalid(self) -> None:
        body, sig = signed('{"event":"order.completed","timestamp":"2026-12-02T10:00:00Z","data":{"x":%s}}' % HUGE)
        with self.assertRaises(Shop2TopupError) as ctx:
            verify_webhook(body, sig, secret=WH_SECRET, tolerance=0)
        self.assertEqual(ctx.exception.code, "WEBHOOK_PAYLOAD_INVALID")


if __name__ == "__main__":
    unittest.main()
