"""Contract 3.1 (buy), 3.2 (wait / wait_many), get_many, list, list_all."""

from __future__ import annotations

import json
import unittest
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, List

from _helpers import ORDER_ID, Call, FakeTransport, fail, make_client, ok, order_json

from shop2topup import Order, Shop2TopupError, TransportTimeout


def created(order: Any) -> Any:
    """POST /orders/create answer: the order sits at data.data."""
    return ok({"success": True, "data": order}, status=201)


def rate_limited(after: int = 20) -> Any:
    return fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=after)


class BuyTests(unittest.TestCase):
    def test_buy_reads_data_data_and_sends_exact_body(self) -> None:
        t = FakeTransport(created(order_json()))
        client, _ = make_client(t)
        order = client.orders.buy(order_id=ORDER_ID, pack_id=999, quantity=2, expected_price=Decimal("0.950000"),
                                  fields={"player_id": 123456789, "server": "Asia"})
        self.assertEqual(order.id, ORDER_ID)
        self.assertEqual(order.status, "pending")
        self.assertFalse(order.is_finished)
        self.assertFalse(order.already_existed)
        self.assertEqual(order.charged, Decimal("0.950000"))
        call = t.calls[0]
        self.assertEqual((call.method, call.path), ("POST", "/orders/create"))
        self.assertEqual(call.json(), {
            "order_id": ORDER_ID, "sub_category_id": 999, "quantity": 2,
            "requirements": {"player_id": "123456789", "server": "Asia"},
            "expected_unit_price": "0.950000",
        })

    def test_expected_price_text_is_sent_unchanged(self) -> None:
        t = FakeTransport(created(order_json()))
        client, _ = make_client(t)
        client.orders.buy(pack_id=1, expected_price="1.5", fields={})
        self.assertEqual(t.calls[0].json()["expected_unit_price"], "1.5")
        self.assertEqual(t.calls[0].json()["requirements"], {})

    def test_local_refusals_make_zero_http_calls(self) -> None:
        # fails if any refusal below reaches the network (money must never move on a bad call)
        t = FakeTransport()
        client, _ = make_client(t)
        cases = [
            ({"pack_id": 1, "fields": {}}, "MISSING_EXPECTED_PRICE"),
            ({"pack_id": 1, "expected_price": None}, "MISSING_EXPECTED_PRICE"),
            ({"pack_id": 1, "expected_price": 0.95}, "MISSING_EXPECTED_PRICE"),
            ({"pack_id": 1, "expected_price": 1}, "MISSING_EXPECTED_PRICE"),
            ({"pack_id": 1, "expected_price": "abc"}, "MISSING_EXPECTED_PRICE"),
            ({"pack_id": 1, "expected_price": "-1.000000"}, "MISSING_EXPECTED_PRICE"),
            ({"pack_id": 1, "expected_price": Decimal("NaN")}, "MISSING_EXPECTED_PRICE"),
            ({"pack_id": 1, "expected_price": "0.95", "quantity": 0}, "INVALID_QUANTITY"),
            ({"pack_id": 1, "expected_price": "0.95", "quantity": -2}, "INVALID_QUANTITY"),
            ({"pack_id": 1, "expected_price": "0.95", "quantity": 1.5}, "INVALID_QUANTITY"),
            ({"pack_id": 1, "expected_price": "0.95", "quantity": True}, "INVALID_QUANTITY"),
            ({"pack_id": 1, "expected_price": "0.95", "order_id": "not-a-uuid"}, "INVALID_UUID_FORMAT"),
            ({"pack_id": 1, "expected_price": "0.95", "fields": {"player_id": ["a", "b"]}}, "INVALID_PARAMETER_FORMAT"),
            ({"pack_id": 1, "expected_price": "0.95", "fields": {"zone": {"x": 1}}}, "INVALID_PARAMETER_FORMAT"),
            ({"pack_id": 1, "expected_price": "0.95", "fields": ["player_id"]}, "INVALID_PARAMETER_FORMAT"),
        ]
        for kwargs, code in cases:
            with self.assertRaises(Shop2TopupError, msg=repr(kwargs)) as ctx:
                client.orders.buy(**kwargs)
            self.assertEqual(ctx.exception.code, code, kwargs)
            self.assertEqual(ctx.exception.action, "FIX_INPUT")
            self.assertFalse(ctx.exception.retryable)
        with self.assertRaises(Shop2TopupError) as field_ctx:
            client.orders.buy(pack_id=1, expected_price="0.95", fields={"player_id": ["a"]}, order_id=ORDER_ID)
        self.assertEqual(field_ctx.exception.details, {"field": "player_id"})
        self.assertEqual(field_ctx.exception.order_id, ORDER_ID)
        for bad in ("nope", 123, None):
            with self.assertRaises(Shop2TopupError) as get_ctx:
                client.orders.get(bad)  # type: ignore[arg-type]
            self.assertEqual(get_ctx.exception.code, "INVALID_UUID_FORMAT")
        with self.assertRaises(Shop2TopupError) as many_ctx:
            client.orders.get_many("not-a-list")
        self.assertEqual(many_ctx.exception.code, "INVALID_ORDER_IDS_FORMAT")
        with self.assertRaises(Shop2TopupError):
            client.players.check(pack_id=1, player_id="1", fields={"server": [1]})
        self.assertEqual(t.calls, [])

    def test_none_fields_skipped_and_scalars_sent_as_strings(self) -> None:
        t = FakeTransport(created(order_json()))
        client, _ = make_client(t)
        client.orders.buy(order_id=ORDER_ID, pack_id=1, expected_price="1.000000",
                          fields={"player_id": 7, "zone_id": None, "vip": True, "n": 2.5, "d": Decimal("1.50")})
        self.assertEqual(t.calls[0].json()["requirements"],
                         {"player_id": "7", "vip": "true", "n": "2.5", "d": "1.50"})

    def test_buy_reads_order_at_data_when_double_envelope_is_gone(self) -> None:
        t = FakeTransport(ok(order_json(), status=201))
        client, _ = make_client(t)
        order = client.orders.buy(order_id=ORDER_ID, pack_id=1, expected_price="0.950000", fields={})
        self.assertEqual(order.id, ORDER_ID)

    def test_buy_without_order_in_answer_is_unexpected_with_order_id(self) -> None:
        t = FakeTransport(ok({"success": True, "data": {"nothing": 1}}, status=201))
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(order_id=ORDER_ID, pack_id=1, expected_price="0.950000", fields={})
        self.assertEqual((ctx.exception.code, ctx.exception.order_id), ("UNEXPECTED_RESPONSE", ORDER_ID))
        self.assertEqual(len(t.calls), 1)  # a 2xx shape problem is never retried (it may have charged)

    def test_timeout_then_duplicate_returns_existing_order(self) -> None:
        # fails if a lost answer becomes a second purchase or an error
        existing = order_json(order_id="placeholder")

        def get_existing(call: Call) -> Any:
            oid = call.path.rsplit("/", 1)[-1]
            return ok(dict(existing, order_id=oid))

        t = FakeTransport(
            TransportTimeout("lost answer"),
            fail("DUPLICATE_ORDER", 409, action="CHECK_ORDER"),
            get_existing,
        )
        client, clock = make_client(t)
        order = client.orders.buy(pack_id=999, expected_price="0.950000", fields={"player_id": "1"})
        self.assertTrue(order.already_existed)
        posts = [c for c in t.calls if c.method == "POST"]
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0].body, posts[1].body)  # identical bytes on every attempt
        sent_id = posts[0].json()["order_id"]
        self.assertEqual(uuid.UUID(sent_id).version, 4)
        self.assertEqual(order.id, sent_id)
        self.assertEqual(t.calls[2].method, "GET")
        self.assertEqual(t.calls[2].path, "/orders/" + sent_id)
        self.assertEqual(len(clock.sleeps), 1)

    def test_same_order_id_on_every_attempt_across_5xx_and_reset(self) -> None:
        t = FakeTransport(
            fail("INTERNAL_ERROR", 500, action="RETRY_LATER", retryable=True, retry_after=30),
            ConnectionResetError("reset"),
            created(order_json()),
        )
        client, _ = make_client(t)
        client.orders.buy(pack_id=1, expected_price="0.950000", fields={"player_id": "1"})
        bodies = {c.body for c in t.calls}
        self.assertEqual(len(t.calls), 3)
        self.assertEqual(len(bodies), 1)

    def test_duplicate_on_first_attempt_is_the_same_purchase(self) -> None:
        t = FakeTransport(fail("DUPLICATE_ORDER", 409, action="CHECK_ORDER"), ok(order_json(status="completed")))
        client, _ = make_client(t)
        order = client.orders.buy(order_id=ORDER_ID, pack_id=1, expected_price="0.950000", fields={"player_id": "1"})
        self.assertTrue(order.already_existed)
        self.assertEqual(order.status, "completed")

    def test_duplicate_then_failed_read_raises_the_read_error_with_order_id(self) -> None:
        t = FakeTransport(fail("DUPLICATE_ORDER", 409, action="CHECK_ORDER"), fail("ORDER_NOT_FOUND", 404))
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(order_id=ORDER_ID, pack_id=1, expected_price="0.950000", fields={})
        self.assertEqual(ctx.exception.code, "ORDER_NOT_FOUND")
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(ctx.exception.order_id, ORDER_ID)

    def test_refusal_carries_order_id_and_is_not_retried(self) -> None:
        t = FakeTransport(fail("INSUFFICIENT_BALANCE", 400, action="TOP_UP"))
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(order_id=ORDER_ID, pack_id=1, expected_price="0.950000", fields={})
        self.assertEqual(ctx.exception.order_id, ORDER_ID)
        self.assertTrue(ctx.exception.is_insufficient_balance())
        self.assertEqual(len(t.calls), 1)


class WaitTests(unittest.TestCase):
    def test_wait_first_check_after_2s_then_every_20s_and_reports_updates(self) -> None:
        # fails if the first check waits a full poll_interval again (10.14: an instant gift card waited 20 s)
        t = FakeTransport(ok(order_json()), ok(order_json()), ok(order_json(status="completed")))
        client, clock = make_client(t)
        seen: List[str] = []
        done = client.orders.wait(ORDER_ID, on_update=lambda o: seen.append(o.status))
        self.assertEqual(done.status, "completed")
        self.assertEqual(clock.sleeps, [2.0, 20.0, 20.0])  # first_poll_delay, then poll_interval
        self.assertEqual(seen, ["pending", "completed"])  # only on change
        self.assertTrue(all(c.path == "/orders/" + ORDER_ID for c in t.calls))

    def test_first_poll_delay_option(self) -> None:
        t = FakeTransport(ok(order_json()), ok(order_json(status="completed")))
        client, clock = make_client(t)
        client.orders.wait(ORDER_ID, first_poll_delay=0, poll_interval=5)
        self.assertEqual(clock.sleeps, [5.0])  # 0 = check at once
        t2 = FakeTransport(ok(order_json(status="completed")))
        client2, clock2 = make_client(t2)
        client2.orders.wait(ORDER_ID, first_poll_delay=7)
        self.assertEqual(clock2.sleeps, [7.0])
        with self.assertRaises(ValueError):
            client2.orders.wait(ORDER_ID, first_poll_delay=-1)
        with self.assertRaises(TypeError):
            client2.orders.wait_many([ORDER_ID], first_poll_delay="soon")  # type: ignore[arg-type]

    def test_poll_interval_minimum_is_one_second(self) -> None:
        t = FakeTransport(ok(order_json()), ok(order_json(status="refunded")))
        client, clock = make_client(t)
        client.orders.wait(ORDER_ID, poll_interval=0.01)
        self.assertEqual(clock.sleeps, [2.0, 1.0])

    def test_429_inside_wait_never_ends_it_and_is_not_counted(self) -> None:
        t = FakeTransport(rate_limited(45), rate_limited(45), rate_limited(45), rate_limited(45),
                          ok(order_json(status="completed")))
        client, clock = make_client(t, max_retries=0)
        done = client.orders.wait(ORDER_ID, poll_interval=5)
        self.assertEqual(done.status, "completed")
        self.assertEqual(clock.sleeps, [2.0, 45.0, 45.0, 45.0, 45.0])

    def test_wait_timeout_carries_last_order(self) -> None:
        t = FakeTransport(*[ok(order_json()) for _ in range(10)])
        client, clock = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.wait(ORDER_ID, timeout=20, poll_interval=3)
        err = ctx.exception
        self.assertEqual(err.code, "WAIT_TIMEOUT")
        self.assertEqual(err.action, "CHECK_ORDER")
        self.assertTrue(err.retryable)
        self.assertTrue(err.order_may_exist)
        self.assertEqual(err.order_id, ORDER_ID)
        self.assertIsInstance(err.order, Order)
        self.assertEqual(err.order.status, "pending")
        self.assertLessEqual(clock.now - 1000.0, 20.0 + 1e-9)
        self.assertEqual(len(t.calls), 7)  # checks at 2,5,8,...,17 and a last one at 20

    def test_other_errors_end_the_wait_with_order_id(self) -> None:
        t = FakeTransport(fail("ORDER_NOT_FOUND", 404))
        client, _ = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.wait(ORDER_ID)
        self.assertEqual((ctx.exception.code, ctx.exception.order_id), ("ORDER_NOT_FOUND", ORDER_ID))


def batch_reply(statuses: Any, not_found: Any = ()) -> Any:
    def reply(call: Call) -> Any:
        ids = call.json()["order_ids"]
        orders = [order_json(order_id=i, status=statuses(i)) for i in ids if i not in not_found]
        return ok({"orders": orders, "not_found": [i for i in ids if i in not_found]})
    return reply


class WaitManyTests(unittest.TestCase):
    def test_finished_pending_and_not_found_without_raising(self) -> None:
        a, b, c = (str(uuid.UUID(int=n)) for n in (1, 2, 3))
        t = FakeTransport(*[batch_reply(lambda i: "completed" if i == a else "pending", not_found=(c,)) for _ in range(30)])
        client, clock = make_client(t)
        updates: List[str] = []
        result = client.orders.wait_many([a, b, c, a], timeout=90, poll_interval=30, on_update=lambda o: updates.append(o.id))
        self.assertEqual([o.id for o in result.finished], [a])
        self.assertEqual([o.id for o in result.pending], [b])
        self.assertEqual(result.pending[0].status, "pending")
        self.assertEqual(result.not_found, [c])
        self.assertEqual(clock.sleeps, [2.0, 30.0, 30.0, 28.0])  # first tick at 2 s, never past the deadline
        self.assertEqual(t.calls[0].json()["order_ids"], [a, b, c])  # duplicates removed
        self.assertEqual(updates, [a, b])  # b never changes after the first sight

    def test_chunks_of_50_one_per_tick_and_429_absorbed(self) -> None:
        ids = [str(uuid.UUID(int=n)) for n in range(1, 121)]
        t = FakeTransport(
            batch_reply(lambda i: "completed"),
            rate_limited(40),
            batch_reply(lambda i: "completed"),
            batch_reply(lambda i: "completed"),
        )
        client, clock = make_client(t, max_retries=0)
        result = client.orders.wait_many(ids, poll_interval=30)
        sizes = [len(c.json()["order_ids"]) for c in t.calls]
        self.assertEqual(sizes, [50, 50, 50, 20])
        self.assertEqual(len(result.finished), 120)
        self.assertEqual(result.pending, [])
        self.assertEqual(clock.sleeps, [2.0, 30.0, 40.0, 30.0])

    def test_ids_never_read_come_back_in_unchecked(self) -> None:
        # ruling 10.3: pending = last-seen orders; unchecked = ids never read before the timeout
        ids = [str(uuid.UUID(int=n)) for n in range(1, 61)]
        t = FakeTransport(batch_reply(lambda i: "pending"))
        client, _ = make_client(t)
        result = client.orders.wait_many(ids, timeout=30, first_poll_delay=30, poll_interval=30)
        self.assertEqual([o.id for o in result.pending], ids[:50])
        self.assertEqual(result.unchecked, ids[50:])
        self.assertEqual(result.finished, [])


class ListTests(unittest.TestCase):
    def test_get_many_splits_by_50(self) -> None:
        ids = [str(uuid.UUID(int=n)) for n in range(1, 121)]
        t = FakeTransport(*[batch_reply(lambda i: "completed") for _ in range(3)])
        client, _ = make_client(t)
        batch = client.orders.get_many(ids)
        self.assertEqual([len(c.json()["order_ids"]) for c in t.calls], [50, 50, 20])
        self.assertEqual(len(batch.orders), 120)
        self.assertEqual(batch.not_found, [])

    def test_list_query_and_pagination(self) -> None:
        t = FakeTransport(ok({"orders": [order_json(status="completed")],
                              "pagination": {"page": 1, "limit": 2, "total": 3, "totalPages": 2}}))
        client, _ = make_client(t)
        page = client.orders.list(status="completed", limit=2, page=1,
                                  from_=datetime(2024, 1, 1, tzinfo=timezone.utc), to="2024-12-31T23:59:59Z")
        self.assertEqual((page.page, page.limit, page.total, page.total_pages), (1, 2, 3, 2))
        self.assertEqual(page.orders[0].status, "completed")
        url = t.calls[0].url
        for part in ("status=completed", "limit=2", "page=1", "created_after=2024-01-01T00%3A00%3A00Z",
                     "created_before=2024-12-31T23%3A59%3A59Z"):
            self.assertIn(part, url)

    def test_list_all_walks_pages_and_sleeps_through_429(self) -> None:
        def page(n: int, total_pages: int) -> Any:
            return ok({"orders": [order_json(order_id=str(uuid.UUID(int=n)))],
                       "pagination": {"page": n, "limit": 1, "total": total_pages, "totalPages": total_pages}})

        t = FakeTransport(page(1, 3), page(2, 3), rate_limited(55), page(3, 3))
        client, clock = make_client(t, max_retries=0)
        it = client.orders.list_all(limit=1)
        self.assertEqual(t.calls, [])  # lazy
        ids = [o.id for o in it]
        self.assertEqual(len(ids), 3)
        self.assertEqual(clock.sleeps, [55.0])
        self.assertIn("page=3", t.calls[-1].url)


if __name__ == "__main__":
    unittest.main()
