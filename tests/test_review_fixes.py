"""Money review A (2026-12-02): contract 10.17 (sticky uncertainty inside buy) and 10.18 (hardening)."""

from __future__ import annotations

import asyncio
import json
import pickle
import unittest
from decimal import Decimal
from typing import Any, List, Optional

from _helpers import API_KEY, ORDER_ID, Call, FakeClock, FakeTransport, fail, make_client, ok, order_json, raw

from shop2topup import AsyncShop2Topup, Shop2TopupError, TransportTimeout

WEBHOOK_SECRET = "whsec_Zq81LmNoPq4455rs"


def price_increased() -> Any:
    return fail("PRICE_INCREASED", 400, details={"current_unit_price": "1.100000", "expected_unit_price": "1.000000"})


def out_of_stock() -> Any:
    return fail("OUT_OF_STOCK", 400, action="RETRY_LATER", retryable=True)


def not_found() -> Any:
    return fail("ORDER_NOT_FOUND", 404, action="CHECK_ORDER")


def order_found(call: Call) -> Any:
    return ok(order_json(order_id=call.path.rsplit("/", 1)[-1]))


def posts(t: FakeTransport) -> List[Call]:
    return [c for c in t.calls if c.method == "POST"]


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


class StickyUncertaintySyncTests(unittest.TestCase):
    """Contract 10.17. Fails if a refusal after a lost answer says "no order" (a caller would pay twice)."""

    def test_a_timeout_then_price_increased_order_exists_returns_it(self) -> None:
        t = FakeTransport(TransportTimeout("lost"), price_increased(), order_found)
        client, _ = make_client(t)
        order = client.orders.buy(order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={"player_id": "1"})
        self.assertTrue(order.already_existed)
        self.assertEqual(order.id, ORDER_ID)
        self.assertEqual(len(t.calls), 3)
        self.assertEqual((t.calls[2].method, t.calls[2].path), ("GET", "/orders/" + ORDER_ID))
        p = posts(t)
        self.assertEqual(p[0].body, p[1].body)
        self.assertEqual(p[0].json()["order_id"], ORDER_ID)

    def test_b_timeout_then_price_increased_not_found_raises_with_may_exist(self) -> None:
        t = FakeTransport(TransportTimeout("lost"), price_increased(), not_found())
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(pack_id=9, expected_price="1.000000", fields={"player_id": "1"})
        err = ctx.exception
        sent_id = posts(t)[0].json()["order_id"]
        self.assertEqual(err.code, "PRICE_INCREASED")
        self.assertTrue(err.order_may_exist)
        self.assertEqual(err.order_id, sent_id)
        self.assertEqual(err.status, 400)
        self.assertEqual(t.calls[2].path, "/orders/" + sent_id)
        self.assertEqual(posts(t)[0].body, posts(t)[1].body)

    def test_c_503_then_out_of_stock_read_fails_raises_with_may_exist(self) -> None:
        t = FakeTransport(raw(503, "Service Unavailable"), out_of_stock(),
                          ConnectionResetError("r"), ConnectionResetError("r"), ConnectionResetError("r"))
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        err = ctx.exception
        self.assertEqual(err.code, "OUT_OF_STOCK")
        self.assertTrue(err.order_may_exist)
        self.assertEqual(err.order_id, ORDER_ID)
        self.assertEqual(len(posts(t)), 2)
        self.assertEqual(posts(t)[0].body, posts(t)[1].body)
        self.assertTrue(all(c.method == "GET" and c.path == "/orders/" + ORDER_ID for c in t.calls[2:]))

    def test_d_first_attempt_price_increased_is_unchanged(self) -> None:
        t = FakeTransport(price_increased())
        client, clock = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        err = ctx.exception
        self.assertEqual(err.code, "PRICE_INCREASED")
        self.assertFalse(err.order_may_exist)
        self.assertEqual(err.order_id, ORDER_ID)
        self.assertEqual(err.current_price, Decimal("1.100000"))
        self.assertEqual(len(t.calls), 1)
        self.assertEqual(clock.sleeps, [])

    def test_uncertain_only_exhausted_keeps_last_uncertain_error(self) -> None:
        t = FakeTransport(raw(503, "down"), raw(503, "down"), raw(503, "down"))
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        err = ctx.exception
        self.assertEqual((err.code, err.status), ("UNEXPECTED_RESPONSE", 503))
        self.assertTrue(err.order_may_exist)
        self.assertEqual(err.order_id, ORDER_ID)
        self.assertEqual(len(t.calls), 3)
        self.assertEqual(len({c.body for c in t.calls}), 1)

    def test_e_connection_error_then_429_too_long_reads_and_returns_order(self) -> None:
        t = FakeTransport(ConnectionResetError("r"),
                          fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=600),
                          order_found)
        client, _ = make_client(t)
        order = client.orders.buy(order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertTrue(order.already_existed)
        self.assertEqual(posts(t)[0].body, posts(t)[1].body)


class StickyUncertaintyAsyncTests(unittest.TestCase):
    def test_a_async_timeout_then_price_increased_order_exists(self) -> None:
        t = FakeTransport(TransportTimeout("lost"), price_increased(), order_found)
        order = async_buy(t, order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertTrue(order.already_existed)
        self.assertEqual(posts(t)[0].body, posts(t)[1].body)

    def test_b_async_timeout_then_price_increased_not_found(self) -> None:
        t = FakeTransport(TransportTimeout("lost"), price_increased(), not_found())
        with self.assertRaises(Shop2TopupError) as ctx:
            async_buy(t, order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertEqual(ctx.exception.code, "PRICE_INCREASED")
        self.assertTrue(ctx.exception.order_may_exist)
        self.assertEqual(ctx.exception.order_id, ORDER_ID)

    def test_d_async_first_attempt_price_increased_unchanged(self) -> None:
        t = FakeTransport(price_increased())
        with self.assertRaises(Shop2TopupError) as ctx:
            async_buy(t, order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertFalse(ctx.exception.order_may_exist)
        self.assertEqual(len(t.calls), 1)


class HardeningTests(unittest.TestCase):
    def test_list_price_parsed_exactly(self) -> None:
        # fails if the JSON number goes through a binary float before Decimal (rounds to ...000000)
        body = ('{"success":true,"data":[{"item_id":1,"name":"Big","category_id":2,"product_type":"topup",'
                '"in_stock":true,"price":900000000.00000051},{"item_id":2,"name":"Small","category_id":2,'
                '"product_type":"topup","in_stock":true,"price":0.95}]}')
        t = FakeTransport(raw(200, body))
        client, _ = make_client(t)
        packs = client.catalog.packs()
        self.assertEqual(packs[0].price, Decimal("900000000.000001"))
        self.assertEqual(packs[1].price, Decimal("0.950000"))

    def test_fractional_retry_after_still_works(self) -> None:
        t = FakeTransport(raw(429, '{"success":false,"error":{"code":"RATE_LIMIT_EXCEEDED","retryable":true,'
                                   '"retry_after":1.5,"details":{"max_quantity":3.0}}}'),
                          ok(None, account={"email": "a@b.c", "wallet": "1.000000"}))
        client, clock = make_client(t)
        self.assertEqual(client.account.get().balance, Decimal("1.000000"))
        self.assertEqual(len(clock.sleeps), 1)
        self.assertGreaterEqual(clock.sleeps[0], 1.5)
        self.assertLessEqual(clock.sleeps[0], 1.75)

    def test_create_answer_that_cannot_be_mapped_keeps_the_order_id(self) -> None:
        t = FakeTransport(ok({"success": True, "data": order_json(order_id="x", charged_amount="not-money")}, status=201))
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(pack_id=1, expected_price="1.000000", fields={})
        err = ctx.exception
        self.assertEqual(err.code, "UNEXPECTED_RESPONSE")
        self.assertTrue(err.order_may_exist)
        self.assertEqual(err.order_id, posts(t)[0].json()["order_id"])

    def test_webhook_secret_redacted_from_response_text(self) -> None:
        t = FakeTransport(raw(502, "<html>upstream leaked %s</html>" % WEBHOOK_SECRET),
                          fail("INVALID_PARAMETER_FORMAT", 400, message="bad header %s" % WEBHOOK_SECRET))
        client, _ = make_client(t, max_retries=0, webhook_secret=WEBHOOK_SECRET)
        errors = []
        for _ in range(2):
            with self.assertRaises(Shop2TopupError) as ctx:
                client.account.get()
            errors.append(ctx.exception)
        for e in errors:
            text = "%s %s %s %r" % (e.message, e.details, json.dumps(e.raw, default=str), e)
            self.assertNotIn(WEBHOOK_SECRET, text)

    def test_webhook_secret_not_in_config_dump(self) -> None:
        for secret in (WEBHOOK_SECRET, WEBHOOK_SECRET.encode("utf-8")):
            client, _ = make_client(FakeTransport(), webhook_secret=secret)
            cfg = client._cfg
            dump = repr(vars(cfg)) + repr(cfg) + repr(client)
            self.assertNotIn(WEBHOOK_SECRET, dump)
            with self.assertRaises(TypeError):
                pickle.dumps(cfg)

    def test_wait_ends_when_retry_after_reaches_past_the_deadline(self) -> None:
        t = FakeTransport(ok(order_json()),
                          fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=30))
        client, clock = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.wait(ORDER_ID, timeout=25, first_poll_delay=2, poll_interval=20)
        err = ctx.exception
        self.assertEqual(err.code, "WAIT_TIMEOUT")
        self.assertIsNotNone(err.order)
        self.assertEqual(len(t.calls), 2)  # no read at the deadline
        self.assertLessEqual(clock.now - 1000.0, 22.0 + 1e-9)

    def test_wait_many_ends_when_retry_after_reaches_past_the_deadline(self) -> None:
        t = FakeTransport(fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=30))
        client, _ = make_client(t)
        res = client.orders.wait_many([ORDER_ID], timeout=10, first_poll_delay=2)
        self.assertEqual(res.unchecked, [ORDER_ID])
        self.assertEqual(len(t.calls), 1)

    def test_unexpected_response_below_500_never_retried(self) -> None:
        t = FakeTransport(raw(403, "<html>Forbidden</html>", {"Retry-After": "2"}))
        client, clock = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.account.get()
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("UNEXPECTED_RESPONSE", 403))
        self.assertEqual(len(t.calls), 1)
        self.assertEqual(clock.sleeps, [])

    def test_non_json_429_with_short_retry_after_is_retried(self) -> None:
        # 10.18 exception: a proxy's 429 without our envelope -> wait Retry-After (<= max_retry_wait), retry
        t = FakeTransport(raw(429, "Too Many Requests", {"Retry-After": "2"}),
                          ok(None, account={"email": "a@b.c", "wallet": "1.000000"}),
                          raw(429, "Too Many Requests", {"Retry-After": "120"}),
                          raw(429, "Too Many Requests"))
        client, clock = make_client(t)
        self.assertEqual(client.account.get().balance, Decimal("1.000000"))
        self.assertEqual(len(clock.sleeps), 1)
        self.assertGreaterEqual(clock.sleeps[0], 2.0)
        self.assertLessEqual(clock.sleeps[0], 2.25)
        for ra in (120, None):
            with self.assertRaises(Shop2TopupError) as ctx:
                client.account.get()
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("UNEXPECTED_RESPONSE", 429))
            self.assertEqual(ctx.exception.retry_after, ra)
        self.assertEqual(len(t.calls), 4)
        self.assertEqual(len(clock.sleeps), 1)

    def test_non_json_429_retried_inside_buy_sync_and_async(self) -> None:
        def created(call: Call) -> Any:
            return ok({"success": True, "data": order_json(order_id=call.json()["order_id"])}, status=201)

        t = FakeTransport(raw(429, "Too Many Requests", {"Retry-After": "2"}), created)
        client, _ = make_client(t)
        order = client.orders.buy(order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertFalse(order.already_existed)
        self.assertEqual(t.calls[0].body, t.calls[1].body)
        t2 = FakeTransport(raw(429, "Too Many Requests", {"Retry-After": "2"}), created)
        order2 = async_buy(t2, order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertEqual(order2.id, ORDER_ID)
        self.assertEqual(len(t2.calls), 2)
        t3 = FakeTransport(raw(403, "<html>Forbidden</html>", {"Retry-After": "2"}))
        with self.assertRaises(Shop2TopupError) as ctx:
            async_buy(t3, order_id=ORDER_ID, pack_id=9, expected_price="1.000000", fields={})
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("UNEXPECTED_RESPONSE", 403))
        self.assertEqual(len(t3.calls), 1)

    def test_any_3xx_is_unexpected_and_not_retried(self) -> None:
        t = FakeTransport(
            fail("RATE_LIMIT_EXCEEDED", 302, retryable=True, retry_after=1, headers={"Location": "https://x.test/"}),
            ok(None, status=301, account={"email": "a@b.c", "wallet": "1.000000"}),
        )
        client, clock = make_client(t)
        for status in (302, 301):
            with self.assertRaises(Shop2TopupError) as ctx:
                client.account.get()
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("UNEXPECTED_RESPONSE", status))
        self.assertEqual(len(t.calls), 2)
        self.assertEqual(clock.sleeps, [])

    def test_expected_price_and_order_id_full_match(self) -> None:
        t = FakeTransport()
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as c1:
            client.orders.buy(pack_id=1, expected_price="1.000000\n", fields={})
        self.assertEqual(c1.exception.code, "MISSING_EXPECTED_PRICE")
        with self.assertRaises(Shop2TopupError) as c2:
            client.orders.buy(pack_id=1, expected_price="1.000000", fields={}, order_id=ORDER_ID + "\n")
        self.assertEqual(c2.exception.code, "INVALID_UUID_FORMAT")
        with self.assertRaises(Shop2TopupError) as c3:
            client.orders.get(ORDER_ID + "\n")
        self.assertEqual(c3.exception.code, "INVALID_UUID_FORMAT")
        self.assertEqual(t.calls, [])


if __name__ == "__main__":
    unittest.main()
