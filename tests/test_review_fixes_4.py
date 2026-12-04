"""Full review (2026-12-04), rulings C1 and C2 (contract 10.20) for Python, sync and async."""

from __future__ import annotations

import asyncio
import unittest
import uuid
from typing import Any, List, Optional, Tuple

from _helpers import API_KEY, Call, FakeClock, FakeTransport, fail, make_client, ok, order_json

from shop2topup import AsyncShop2Topup, Shop2TopupError

IDS = [str(uuid.UUID(int=n)) for n in range(1, 121)]


def batch_reply(call: Call) -> Any:
    asked = call.json()["order_ids"]
    return ok({"orders": [order_json(order_id=i) for i in asked], "not_found": []})


def limited(after: int) -> Any:
    return fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=after)


def prepaid_row() -> Any:
    return order_json(order_id="", status="completed", subcategory_name="Prepaid code")


def page(n: int, rows: List[Any], total: int = 3, total_pages: int = 3) -> Any:
    return ok({"orders": rows, "pagination": {"page": n, "limit": 1, "total": total, "totalPages": total_pages}})


class AsyncFake:
    def __init__(self, sync: FakeTransport) -> None:
        self.sync = sync

    async def __call__(self, method: str, url: str, headers: Any, body: Optional[bytes], timeout: float) -> Any:
        await asyncio.sleep(0)
        return self.sync(method, url, headers, body, timeout)


def make_async(t: FakeTransport, **options: Any) -> Tuple[AsyncShop2Topup, FakeClock]:
    clock = FakeClock()

    async def fake_sleep(seconds: float) -> None:
        clock.sleep(seconds)

    client = AsyncShop2Topup(API_KEY, base_url="https://api.test/endpoints/v1", transport=AsyncFake(t),
                             clock=clock.clock, sleep=fake_sleep, **options)
    return client, clock


class GetManyChunkLimitTests(unittest.TestCase):
    # fails if get_many raises RATE_LIMIT_EXCEEDED after the first chunk and drops the orders already read
    def test_429_on_third_chunk_sleeps_retry_after_and_resends(self) -> None:
        t = FakeTransport(batch_reply, batch_reply, limited(60), batch_reply)
        client, clock = make_client(t)
        res = client.orders.get_many(IDS)
        self.assertEqual([o.id for o in res.orders], IDS)
        self.assertEqual(res.not_found, [])
        self.assertEqual(clock.sleeps, [60.0])
        self.assertEqual(len(t.calls), 4)
        self.assertEqual(t.calls[3].body, t.calls[2].body)
        self.assertEqual(t.calls[3].json()["order_ids"], IDS[100:])

    def test_429_between_chunks_absorbed_with_max_retries_0_and_long_wait(self) -> None:
        t = FakeTransport(batch_reply, limited(5400), batch_reply, batch_reply)
        client, clock = make_client(t, max_retries=0)
        res = client.orders.get_many(IDS)
        self.assertEqual(len(res.orders), 120)
        self.assertEqual(clock.sleeps, [5400.0])

    # fails if the absorb loop also covers the first chunk
    def test_first_chunk_429_above_max_retry_wait_raises_at_once(self) -> None:
        t = FakeTransport(limited(60))
        client, clock = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.get_many(IDS)
        self.assertEqual(ctx.exception.code, "RATE_LIMIT_EXCEEDED")
        self.assertEqual(ctx.exception.retry_after, 60)
        self.assertEqual(clock.sleeps, [])
        self.assertEqual(len(t.calls), 1)

    def test_async_429_on_third_chunk_sleeps_and_resends(self) -> None:
        t = FakeTransport(batch_reply, batch_reply, limited(60), batch_reply)

        async def go() -> Any:
            client, clock = make_async(t)
            return await client.orders.get_many(IDS), clock

        res, clock = asyncio.run(go())
        self.assertEqual([o.id for o in res.orders], IDS)
        self.assertEqual(clock.sleeps, [60.0])
        self.assertEqual(len(t.calls), 4)

    def test_async_first_chunk_429_raises_at_once(self) -> None:
        t = FakeTransport(limited(60))

        async def go() -> Any:
            client, clock = make_async(t)
            with self.assertRaises(Shop2TopupError) as ctx:
                await client.orders.get_many(IDS)
            return ctx.exception, clock

        err, clock = asyncio.run(go())
        self.assertEqual(err.code, "RATE_LIMIT_EXCEEDED")
        self.assertEqual(clock.sleeps, [])


class ListWithoutOrderIdTests(unittest.TestCase):
    # fails if a prepaid-code purchase comes back as an Order with id ''
    def test_list_leaves_out_rows_without_order_id_and_keeps_server_counts(self) -> None:
        t = FakeTransport(ok({"orders": [prepaid_row(), order_json(order_id=IDS[0], status="completed")],
                              "pagination": {"page": 1, "limit": 2, "total": 2, "totalPages": 1}}))
        client, _ = make_client(t)
        p = client.orders.list(limit=2)
        self.assertEqual([o.id for o in p.orders], [IDS[0]])
        self.assertEqual((p.page, p.limit, p.total, p.total_pages), (1, 2, 2, 1))

    # fails if list_all yields id '' or stops at a page whose rows were all left out
    def test_list_all_skips_them_and_does_not_stop_on_a_page_of_only_those(self) -> None:
        t = FakeTransport(page(1, [prepaid_row()]), page(2, [order_json(order_id=IDS[1])]), page(3, [prepaid_row()]))
        client, _ = make_client(t)
        self.assertEqual([o.id for o in client.orders.list_all(limit=1)], [IDS[1]])
        self.assertEqual(len(t.calls), 3)

    def test_async_list_and_list_all(self) -> None:
        t = FakeTransport(
            ok({"orders": [prepaid_row(), order_json(order_id=IDS[0])],
                "pagination": {"page": 1, "limit": 2, "total": 2, "totalPages": 1}}),
            page(1, [prepaid_row()]), page(2, [order_json(order_id=IDS[1])]), page(3, [prepaid_row()]),
        )

        async def go() -> Any:
            client, _ = make_async(t)
            p = await client.orders.list(limit=2)
            all_ids = [o.id async for o in client.orders.list_all(limit=1)]
            return p, all_ids

        p, all_ids = asyncio.run(go())
        self.assertEqual([o.id for o in p.orders], [IDS[0]])
        self.assertEqual(p.total, 2)
        self.assertEqual(all_ids, [IDS[1]])
        self.assertEqual(len(t.calls), 4)


if __name__ == "__main__":
    unittest.main()
