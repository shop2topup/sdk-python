"""AsyncShop2Topup with a fake async transport and a fake clock (no httpx needed)."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any, List, Optional

from _helpers import API_KEY, KEY_SECRET, ORDER_ID, FakeClock, FakeTransport, fail, ok, order_json

from shop2topup import AsyncShop2Topup, Shop2TopupError, TransportTimeout


class AsyncFake:
    def __init__(self, sync: FakeTransport) -> None:
        self.sync = sync

    async def __call__(self, method: str, url: str, headers: Any, body: Optional[bytes], timeout: float) -> Any:
        await asyncio.sleep(0)
        return self.sync(method, url, headers, body, timeout)


def make_async(t: FakeTransport, **options: Any) -> "tuple[AsyncShop2Topup, FakeClock]":
    clock = FakeClock()

    async def fake_sleep(seconds: float) -> None:
        clock.sleep(seconds)

    client = AsyncShop2Topup(API_KEY, base_url="https://api.test/endpoints/v1", transport=AsyncFake(t),
                             clock=clock.clock, sleep=fake_sleep, **options)
    return client, clock


class AsyncClientTests(unittest.TestCase):
    def test_buy_lost_answer_then_duplicate(self) -> None:
        t = FakeTransport(TransportTimeout("lost"), fail("DUPLICATE_ORDER", 409, action="CHECK_ORDER"),
                          lambda call: ok(order_json(order_id=call.path.rsplit("/", 1)[-1])))

        async def go() -> Any:
            client, _ = make_async(t)
            async with client:
                return await client.orders.buy(pack_id=1, expected_price="0.950000", fields={"player_id": "1"})

        order = asyncio.run(go())
        self.assertTrue(order.already_existed)
        posts = [c for c in t.calls if c.method == "POST"]
        self.assertEqual(posts[0].body, posts[1].body)

    def test_wait_with_async_on_update_and_429(self) -> None:
        t = FakeTransport(ok(order_json()),
                          fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=50),
                          ok(order_json(status="completed")))
        seen: List[str] = []

        async def on_update(order: Any) -> None:
            await asyncio.sleep(0)
            seen.append(order.status)

        async def go() -> Any:
            client, clock = make_async(t, max_retries=0)
            done = await client.orders.wait(ORDER_ID, on_update=on_update)
            return done, clock

        done, clock = asyncio.run(go())
        self.assertEqual(done.status, "completed")
        self.assertEqual(seen, ["pending", "completed"])
        self.assertEqual(clock.sleeps, [2.0, 20.0, 50.0])  # first check after first_poll_delay (2 s)

    def test_local_refusal_and_list_all(self) -> None:
        def page(n: int) -> Any:
            return ok({"orders": [order_json(order_id="00000000-0000-4000-8000-00000000000%d" % n)],
                       "pagination": {"page": n, "limit": 1, "total": 2, "totalPages": 2}})

        t = FakeTransport(page(1), page(2))

        async def go() -> Any:
            client, _ = make_async(t)
            with self.assertRaises(Shop2TopupError) as ctx:
                await client.orders.buy(pack_id=1, fields={})
            self.assertEqual(ctx.exception.code, "MISSING_EXPECTED_PRICE")
            self.assertEqual(t.calls, [])
            return [o.id async for o in client.orders.list_all(limit=1)]

        ids = asyncio.run(go())
        self.assertEqual(len(ids), 2)

    def test_repr_hides_key(self) -> None:
        client, _ = make_async(FakeTransport())
        self.assertNotIn(KEY_SECRET, repr(client))


if __name__ == "__main__":
    unittest.main()
