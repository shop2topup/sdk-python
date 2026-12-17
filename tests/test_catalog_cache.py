"""The kept catalogue lists (contract 10.21): the API allows 2 calls a minute per list."""

from __future__ import annotations

import asyncio
import threading
import unittest
from typing import Any, Callable, List, Optional

from _helpers import API_KEY, FakeClock, fail, ok

from shop2topup import AsyncShop2Topup, Shop2Topup, Shop2TopupError

BASE = "https://api.test/endpoints/v1"
GAMES = [{"id": 1, "name": "Mobile", "image_url": "https://img/1.webp"}, {"id": 2, "name": "Cards"}]
CATEGORIES = [
    {"id": 10, "name": "Free Fire", "big_category_id": 1, "big_category_name": "Mobile", "image_url": "https://img/10.webp"},
    {"id": 20, "name": "Steam", "big_category_id": 2, "big_category_name": "Cards"},
]


def packs(price: float = 0.95) -> List[Any]:
    return [
        {"item_id": 100, "name": "100 Diamonds", "category_id": 10, "price": price, "in_stock": True, "product_type": "topup", "conditions": {}},
        {"item_id": 200, "name": "Steam 10", "category_id": 20, "price": 10, "in_stock": True, "product_type": "voucher", "conditions": {}},
    ]


BUSY = fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=45)


class Server:
    """Answers the three lists like the API; ``down`` may answer instead."""

    def __init__(self) -> None:
        self.calls: List[str] = []
        self.down: Optional[Any] = None
        self.price = 0.95

    def __call__(self, method: str, url: str, headers: Any, body: Any, timeout: float) -> Any:
        path = url[len(BASE):]
        self.calls.append(path)
        if isinstance(self.down, BaseException):
            raise self.down
        if self.down is not None:
            return self.down
        name = path.split("?")[0]
        return ok({"/catalog/big-categories": GAMES, "/catalog/categories": CATEGORIES}.get(name) or packs(self.price))


def sync_client(server: Callable[..., Any], clock: Optional[FakeClock] = None, **options: Any) -> "tuple[Shop2Topup, FakeClock]":
    clock = clock or FakeClock()
    key = options.pop("api_key", API_KEY)
    return Shop2Topup(key, base_url=BASE, transport=server, clock=clock.clock, sleep=clock.sleep, **options), clock


class CatalogCacheTests(unittest.TestCase):
    def test_ten_searches_load_each_list_once_also_from_threads(self) -> None:
        s = Server()
        client, _ = sync_client(s)
        found: List[List[int]] = []
        threads = [threading.Thread(target=lambda: found.append([p.id for p in client.catalog.find("diamonds")])) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for _ in range(5):
            self.assertEqual([p.id for p in client.catalog.find("steam")], [200])
        self.assertEqual(found, [[100]] * 5)
        self.assertEqual(sorted(s.calls), ["/catalog/big-categories?for_ui=true", "/catalog/categories?for_ui=true", "/catalog/subcategories"])

    def test_category_after_category_is_one_call(self) -> None:
        s = Server()
        client, _ = sync_client(s)
        self.assertEqual([p.id for p in client.catalog.packs(category_id=10)], [100])
        self.assertEqual([p.id for p in client.catalog.packs(category_id="20")], [200])  # type: ignore[arg-type]
        self.assertEqual(client.catalog.packs(category_id=999), [])
        self.assertEqual(len(client.catalog.packs()), 2)
        self.assertEqual(len(s.calls), 1)
        self.assertEqual([c.id for c in client.catalog.categories(game_id=2)], [20])
        self.assertIsNone(client.catalog.categories(game_id=1)[0].image_url)
        self.assertEqual(client.catalog.categories(game_id=1, with_images=True)[0].image_url, "https://img/10.webp")
        self.assertEqual(len(s.calls), 2)

    def test_loaded_again_after_five_minutes_not_before(self) -> None:
        s = Server()
        client, clock = sync_client(s)
        client.catalog.packs()
        clock.now += 299
        client.catalog.packs()
        self.assertEqual(len(s.calls), 1)
        s.price = 1.5
        clock.now += 2
        self.assertEqual(str(client.catalog.packs()[0].price), "1.500000")
        self.assertEqual(len(s.calls), 2)

    def test_failed_reload_serves_the_old_list(self) -> None:
        for down in (BUSY, OSError("socket hang up"), fail("INTERNAL_ERROR", 500)):
            with self.subTest(down=type(down).__name__):
                s = Server()
                client, clock = sync_client(s)
                client.catalog.packs()
                s.down = down
                clock.now += 301
                self.assertEqual(len(client.catalog.packs()), 2)
                self.assertEqual(len(client.catalog.packs()), 2)
                self.assertEqual(len(s.calls), 2)  # one attempt, then quiet for a minute
                self.assertEqual(clock.sleeps, [])  # nobody waits
                clock.now += 61
                client.catalog.packs()
                self.assertEqual(len(s.calls), 3)
                clock.now += 3600
                with self.assertRaises(Shop2TopupError):
                    client.catalog.packs()

    def test_refused_key_is_not_hidden_and_a_failed_first_load_is_not_kept(self) -> None:
        s = Server()
        client, clock = sync_client(s)
        client.catalog.packs()
        s.down = fail("INVALID_API_KEY", 401)
        clock.now += 301
        for _ in range(2):
            with self.assertRaises(Shop2TopupError) as ctx:
                client.catalog.packs()
            self.assertEqual(ctx.exception.code, "INVALID_API_KEY")
        s.down = None
        self.assertEqual(len(client.catalog.packs()), 2)

    def test_off_and_two_keys_never_share(self) -> None:
        s = Server()
        off, _ = sync_client(s, catalog_cache=0)
        off.catalog.packs(category_id=10)
        off.catalog.packs(category_id=10)
        self.assertEqual(s.calls, ["/catalog/subcategories?categoryId=10"] * 2)
        a, _ = sync_client(s)
        b, _ = sync_client(s, api_key="other.key")
        a.catalog.packs()
        b.catalog.packs()
        self.assertEqual(len(s.calls), 4)
        a.catalog.packs(category_id="abc")  # type: ignore[arg-type]
        self.assertEqual(s.calls[4], "/catalog/subcategories?categoryId=abc")  # the server refuses it, as before
        with self.assertRaises(ValueError):
            sync_client(s, catalog_cache=-1)

    def test_changing_a_returned_pack_does_not_change_the_next_answer(self) -> None:
        client, _ = sync_client(Server())
        for get in (client.catalog.packs, lambda: client.catalog.find("diamonds")):
            pack = get()[0]
            pack.name = "changed"
            pack.raw["conditions"]["x"] = 1
            self.assertEqual((get()[0].name, get()[0].raw["conditions"]), ("100 Diamonds", {}))

    def test_async_client_shares_one_load_and_works_in_a_second_event_loop(self) -> None:
        s = Server()

        async def transport(*args: Any) -> Any:
            await asyncio.sleep(0)
            return s(*args)

        clock = FakeClock()
        client = AsyncShop2Topup(API_KEY, base_url=BASE, transport=transport, clock=clock.clock)

        async def searches() -> List[List[int]]:
            got = await asyncio.gather(*[client.catalog.find("diamonds") for _ in range(5)])
            return [[p.id for p in r] for r in got]

        self.assertEqual(asyncio.run(searches()), [[100]] * 5)
        self.assertEqual(len(s.calls), 3)

        async def browse() -> List[int]:
            return [len(await client.catalog.packs(category_id=c)) for c in (10, 20)]

        self.assertEqual(asyncio.run(browse()), [1, 1])
        self.assertEqual(len(s.calls), 3)
        clock.now += 301
        s.down = BUSY
        self.assertEqual(asyncio.run(browse()), [1, 1])  # the old list
        self.assertEqual(len(s.calls), 4)


if __name__ == "__main__":
    unittest.main()
