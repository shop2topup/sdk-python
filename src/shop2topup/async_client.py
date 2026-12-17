"""The asynchronous client: ``AsyncShop2Topup``.

Same surface as ``Shop2Topup`` with ``async def`` methods. The default transport needs
``httpx`` (``pip install "shop2topup[async]"``); pass ``transport=`` (an ``async`` callable
with the shape described in ``shop2topup.transport``) to use anything else.
"""

from __future__ import annotations

import asyncio
import inspect
import time
import weakref
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from . import _flows as flows
from ._catalog_cache import CatalogCache, KeptList
from ._flows import Call, Config, Flow, Now, Send, Sleep, T
from ._util import int_id
from .client import (
    DEFAULT_CATALOG_CACHE,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_RETRY_WAIT,
    DEFAULT_TIMEOUT,
    WAIT_FIRST_POLL,
    WAIT_MANY_POLL,
    WAIT_POLL,
    WAIT_TIMEOUT,
    Money,
    WebhooksService,
    make_catalog_cache,
    make_config,
)
from .errors import Shop2TopupError
from .models import (
    Account,
    Category,
    Field,
    Game,
    Order,
    OrderBatch,
    OrderPage,
    Pack,
    PackPrice,
    PlayerCheck,
    WaitManyResult,
)
from .transport import AsyncTransport, TransportResult, TransportTimeout, is_timeout

__all__ = ["AsyncShop2Topup", "HttpxTransport"]

AsyncOnUpdate = Callable[[Order], Union[Any, Awaitable[Any]]]


class HttpxTransport:
    """Default async transport on ``httpx.AsyncClient`` (no redirects followed)."""

    def __init__(self) -> None:
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - depends on the environment
            raise ImportError(
                'AsyncShop2Topup needs httpx: pip install "shop2topup[async]" (or pass transport=)'
            ) from exc
        self._httpx = httpx
        self._client: Any = httpx.AsyncClient(follow_redirects=False)

    async def __call__(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        timeout: float,
    ) -> TransportResult:
        try:
            resp = await self._client.request(method, url, headers=headers, content=body, timeout=timeout)
        except self._httpx.TimeoutException:
            raise TransportTimeout("request timed out") from None
        return resp.status_code, {k.lower(): v for k, v in resp.headers.items()}, resp.content

    async def aclose(self) -> None:
        await self._client.aclose()


class _AsyncRunner:
    def __init__(
        self,
        transport: AsyncTransport,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[Any]],
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._sleep = sleep

    def now(self) -> float:
        return float(self._clock())

    async def __call__(self, flow: Flow[T]) -> T:
        value: Any = None
        while True:
            try:
                effect = flow.send(value)
            except StopIteration as stop:
                return stop.value  # type: ignore[no-any-return]
            value = await self._perform(effect)

    async def _perform(self, effect: Any) -> Any:
        if isinstance(effect, Send):
            try:
                return await self._transport(effect.method, effect.url, effect.headers, effect.body, effect.timeout)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                return flows.transport_failure(exc, is_timeout(exc))
        if isinstance(effect, Sleep):
            if effect.seconds > 0:
                await self._sleep(effect.seconds)
            return None
        if isinstance(effect, Now):
            return self._clock()
        if isinstance(effect, Call):
            result = effect.fn(effect.arg)
            if inspect.isawaitable(result):
                await result
            return None
        raise TypeError("unknown effect %r" % (effect,))


class AsyncAccountService:
    def __init__(self, cfg: Config, run: _AsyncRunner) -> None:
        self._cfg = cfg
        self._run = run

    async def get(self) -> Account:
        return await self._run(flows.account_get(self._cfg))


class AsyncCatalogService:
    """Same rules as the sync ``CatalogService``: whole lists are kept for ``catalog_cache`` seconds."""

    def __init__(self, cfg: Config, run: _AsyncRunner, cache: Optional[CatalogCache] = None) -> None:
        self._cfg = cfg
        self._run = run
        self._cache = cache
        # An asyncio.Lock belongs to one event loop; a client may be used from several.
        self._locks: Any = weakref.WeakKeyDictionary()

    def _lock(self, key: Tuple[str, Optional[str]]) -> asyncio.Lock:
        of_loop: Dict[Tuple[str, Optional[str]], asyncio.Lock] = self._locks.setdefault(asyncio.get_running_loop(), {})
        if key not in of_loop:
            of_loop[key] = asyncio.Lock()
        return of_loop[key]

    async def _whole(self, cache: CatalogCache, path: str, locale: Optional[str] = None) -> KeptList:
        key = (path, locale)
        slot = cache.slot(key)
        seen = slot.failures
        serve, _ = slot.look(self._run.now())
        if serve is not None:
            return serve
        async with self._lock(key):  # one load at a time; the other tasks wait for its result
            serve, old = slot.look(self._run.now())
            if serve is not None:
                return serve
            slot.raise_if_failed_since(seen)
            try:
                rows, locked = await self._run(flows.catalog_whole(self._cfg, path, locale, once=old is not None))
            except Shop2TopupError as err:
                return slot.failed(self._run.now(), old, err)
            return slot.loaded(self._run.now(), KeptList(rows, locked))

    async def games(self, *, locale: Optional[str] = None, with_images: bool = False) -> List[Game]:
        if self._cache is not None:
            return flows.games_from((await self._whole(self._cache, flows.GAMES_PATH, locale)).rows, with_images)
        return await self._run(flows.catalog_games(self._cfg, locale, with_images))

    async def categories(self, *, game_id: Optional[int] = None, locale: Optional[str] = None, with_images: bool = False) -> List[Category]:
        game_id = int_id(game_id)
        if self._cache is not None and flows.can_filter(game_id):
            return flows.categories_from((await self._whole(self._cache, flows.CATEGORIES_PATH)).rows, game_id, with_images)
        return await self._run(flows.catalog_categories(self._cfg, game_id, locale, with_images))

    async def packs(self, *, category_id: Optional[int] = None, locale: Optional[str] = None, with_images: bool = False) -> List[Pack]:
        category_id = int_id(category_id)
        if self._cache is not None and flows.can_filter(category_id):
            kept = await self._whole(self._cache, flows.PACKS_PATH)
            return flows.packs_from(kept.rows, kept.locked, category_id)
        return await self._run(flows.catalog_packs(self._cfg, category_id, locale, with_images))

    async def price(self, pack_id: int) -> PackPrice:
        return await self._run(flows.catalog_price(self._cfg, pack_id))

    async def fields(self, category_id: int) -> List[Field]:
        return await self._run(flows.catalog_fields(self._cfg, category_id))

    async def find(self, text: str, *, type: Optional[str] = None) -> List[Pack]:
        if self._cache is not None:
            games = await self._whole(self._cache, flows.GAMES_PATH)
            categories = await self._whole(self._cache, flows.CATEGORIES_PATH)
            packs = await self._whole(self._cache, flows.PACKS_PATH)
            return flows.find_in(games, categories, packs, text, type)
        return await self._run(flows.catalog_find(self._cfg, text, type))


class AsyncPlayersService:
    def __init__(self, cfg: Config, run: _AsyncRunner) -> None:
        self._cfg = cfg
        self._run = run

    async def check(self, *, pack_id: int, player_id: str, fields: Optional[Mapping[str, Any]] = None) -> PlayerCheck:
        return await self._run(flows.players_check(self._cfg, pack_id, player_id, fields))


class AsyncOrdersService:
    def __init__(self, cfg: Config, run: _AsyncRunner) -> None:
        self._cfg = cfg
        self._run = run

    async def buy(
        self,
        *,
        pack_id: int,
        expected_price: Money = flows._MISSING,
        fields: Optional[Mapping[str, Any]] = None,
        quantity: int = 1,
        order_id: Optional[str] = None,
    ) -> Order:
        oid, body = flows.build_buy_body(pack_id, quantity, expected_price, fields, order_id)
        return await self._run(flows.orders_buy(self._cfg, oid, body))

    async def get(self, order_id: str) -> Order:
        return await self._run(flows.orders_get(self._cfg, order_id))

    async def get_many(self, order_ids: Sequence[str]) -> OrderBatch:
        return await self._run(flows.orders_get_many(self._cfg, order_ids))

    async def list(
        self,
        *,
        status: Optional[str] = None,
        from_: Any = None,
        to: Any = None,
        page: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> OrderPage:
        return await self._run(flows.orders_list(self._cfg, status, from_, to, page, limit))

    async def list_all(
        self,
        *,
        status: Optional[str] = None,
        from_: Any = None,
        to: Any = None,
        limit: int = 100,
    ) -> AsyncIterator[Order]:
        page = 1
        while True:
            result, rows = await self._run(
                flows.orders_list_rows(self._cfg, status, from_, to, page, limit, absorb_429=True)
            )
            for order in result.orders:
                yield order
            # A page whose rows were all left out (no order id) is not the end: stop on an empty server page.
            if rows == 0 or page >= result.total_pages:
                return
            page += 1

    async def wait(
        self,
        order_id: str,
        *,
        timeout: float = WAIT_TIMEOUT,
        first_poll_delay: float = WAIT_FIRST_POLL,
        poll_interval: float = WAIT_POLL,
        on_update: Optional[AsyncOnUpdate] = None,
    ) -> Order:
        return await self._run(
            flows.orders_wait(self._cfg, order_id, timeout, first_poll_delay, poll_interval, on_update)
        )

    async def wait_many(
        self,
        order_ids: Sequence[str],
        *,
        timeout: float = WAIT_TIMEOUT,
        first_poll_delay: float = WAIT_FIRST_POLL,
        poll_interval: float = WAIT_MANY_POLL,
        on_update: Optional[AsyncOnUpdate] = None,
    ) -> WaitManyResult:
        return await self._run(
            flows.orders_wait_many(self._cfg, order_ids, timeout, first_poll_delay, poll_interval, on_update)
        )


class AsyncShop2Topup:
    """Async Shop2Topup client. Same options and methods as ``Shop2Topup``; ``transport`` and
    ``sleep`` are ``async`` callables. Use ``async with AsyncShop2Topup() as s2t:`` or call ``aclose()``."""

    account: AsyncAccountService
    catalog: AsyncCatalogService
    players: AsyncPlayersService
    orders: AsyncOrdersService
    webhooks: WebhooksService

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_retry_wait: float = DEFAULT_MAX_RETRY_WAIT,
        webhook_secret: Optional[str] = None,
        user_agent: Optional[str] = None,
        transport: Optional[AsyncTransport] = None,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], Awaitable[Any]]] = None,
        catalog_cache: float = DEFAULT_CATALOG_CACHE,
    ) -> None:
        self._cfg = make_config(api_key, base_url, timeout, max_retries, max_retry_wait, webhook_secret, user_agent)
        if transport is not None and not callable(transport):
            raise TypeError("transport must be an async callable")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be a callable returning epoch seconds")
        if sleep is not None and not callable(sleep):
            raise TypeError("sleep must be an async callable taking seconds")
        self._owned: Optional[HttpxTransport] = None
        if transport is None:
            self._owned = HttpxTransport()
            transport = self._owned
        the_clock = clock or time.time
        run = _AsyncRunner(transport, the_clock, sleep or asyncio.sleep)
        self.account = AsyncAccountService(self._cfg, run)
        self.catalog = AsyncCatalogService(self._cfg, run, make_catalog_cache(catalog_cache))
        self.players = AsyncPlayersService(self._cfg, run)
        self.orders = AsyncOrdersService(self._cfg, run)
        self.webhooks = WebhooksService(self._cfg, the_clock)

    @staticmethod
    def new_order_id() -> str:
        return flows.new_order_id()

    @property
    def base_url(self) -> str:
        return self._cfg.base_url

    async def aclose(self) -> None:
        if self._owned is not None:
            await self._owned.aclose()

    async def __aenter__(self) -> "AsyncShop2Topup":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return "AsyncShop2Topup(key=%s.****, base_url=%r)" % (self._cfg.secret.key_id, self._cfg.base_url)

    __str__ = __repr__
