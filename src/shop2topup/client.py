"""The synchronous client: ``Shop2Topup``. Standard library only."""

from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from . import _flows as flows
from ._catalog_cache import CatalogCache, KeptList
from ._flows import Call, Config, Flow, Now, Send, Sleep, T
from ._util import Secret, int_id, valid_api_key
from .error_codes import ErrorCode
from .errors import Shop2TopupError, sdk_error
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
    WebhookEvent,
)
from .transport import Transport, UrllibTransport, is_timeout
from .webhooks import DEFAULT_TOLERANCE, RawBody, SignatureHeader, verify_webhook

__all__ = ["Shop2Topup", "make_config"]

Money = Union[Decimal, str]
OnUpdate = Callable[[Order], Any]

DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_MAX_RETRY_WAIT = 30.0
DEFAULT_CATALOG_CACHE = 300.0
WAIT_TIMEOUT = 600.0
WAIT_FIRST_POLL = 2.0
WAIT_POLL = 20.0
WAIT_MANY_POLL = 30.0


def make_config(
    api_key: Optional[str],
    base_url: Optional[str],
    timeout: float,
    max_retries: int,
    max_retry_wait: float,
    webhook_secret: Optional[Union[str, bytes]],
    user_agent: Optional[str],
) -> Config:
    """Resolve options (env fallbacks) and check them locally.

    A bad key -> ``Shop2TopupError(INVALID_API_KEY_FORMAT)``; any other bad option -> ``TypeError``/``ValueError``.
    """
    key = api_key if api_key is not None else (os.environ.get("SHOP2TOPUP_API_KEY") or None)
    if key is None or (isinstance(key, str) and not key.strip()):
        raise sdk_error(
            ErrorCode.INVALID_API_KEY_FORMAT,
            "No API key: pass api_key= or set SHOP2TOPUP_API_KEY (format <keyId>.<secret>)",
        )
    if not isinstance(key, str) or not valid_api_key(key.strip()):
        raise sdk_error(
            ErrorCode.INVALID_API_KEY_FORMAT,
            "The API key does not look like <keyId>.<secret> (one dot, both parts non-empty, no spaces)",
        )
    key = key.strip()
    url = base_url if base_url is not None else (os.environ.get("SHOP2TOPUP_BASE_URL") or flows.DEFAULT_BASE_URL)
    if not isinstance(url, str):
        raise TypeError("base_url must be a string")
    url = url.strip().rstrip("/")
    if not re.match(r"^https?://[^/\s]+", url, re.IGNORECASE):
        raise ValueError("base_url must be an http(s) URL")
    if isinstance(max_retries, bool) or not isinstance(max_retries, int):
        raise TypeError("max_retries must be an integer >= 0")
    if max_retries < 0:
        raise ValueError("max_retries must be an integer >= 0")
    if user_agent is not None and not isinstance(user_agent, str):
        raise TypeError("user_agent must be a string")
    if webhook_secret is not None and not isinstance(webhook_secret, (str, bytes)):
        raise TypeError("webhook_secret must be a string")
    return Config(
        secret=Secret(key),
        base_url=url,
        timeout=flows.seconds_option("timeout", timeout),
        max_retries=max_retries,
        max_retry_wait=flows.seconds_option("max_retry_wait", max_retry_wait, allow_zero=True),
        webhook_secret=webhook_secret,
        user_agent=user_agent,
    )


def make_catalog_cache(seconds: float) -> Optional[CatalogCache]:
    keep = flows.seconds_option("catalog_cache", seconds, allow_zero=True)
    return CatalogCache(keep) if keep > 0 else None


class _Runner:
    """Performs the effects of a flow synchronously."""

    def __init__(self, transport: Transport, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self._transport = transport
        self._clock = clock
        self._sleep = sleep

    def now(self) -> float:
        return float(self._clock())

    def __call__(self, flow: Flow[T]) -> T:
        value: Any = None
        while True:
            try:
                effect = flow.send(value)
            except StopIteration as stop:
                return stop.value  # type: ignore[no-any-return]
            value = self._perform(effect)

    def _perform(self, effect: Any) -> Any:
        if isinstance(effect, Send):
            try:
                return self._transport(effect.method, effect.url, effect.headers, effect.body, effect.timeout)
            except Exception as exc:  # no answer arrived
                return flows.transport_failure(exc, is_timeout(exc))
        if isinstance(effect, Sleep):
            if effect.seconds > 0:
                self._sleep(effect.seconds)
            return None
        if isinstance(effect, Now):
            return self._clock()
        if isinstance(effect, Call):
            effect.fn(effect.arg)
            return None
        raise TypeError("unknown effect %r" % (effect,))


class AccountService:
    def __init__(self, cfg: Config, run: _Runner) -> None:
        self._cfg = cfg
        self._run = run

    def get(self) -> Account:
        """Email and wallet balance (``Decimal``)."""
        return self._run(flows.account_get(self._cfg))


class CatalogService:
    """Games -> categories -> packs, prices, per-category fields.

    The API allows 2 calls a minute for each of the three lists. So ``games``, ``categories``,
    ``packs`` and ``find`` load a whole list once, keep it for ``catalog_cache`` seconds (default
    300) and filter it on your side. ``price`` and ``fields`` are always live.
    """

    def __init__(self, cfg: Config, run: _Runner, cache: Optional[CatalogCache] = None) -> None:
        self._cfg = cfg
        self._run = run
        self._cache = cache
        self._guard = threading.Lock()
        self._locks: Dict[Tuple[str, Optional[str]], threading.Lock] = {}

    def _whole(self, cache: CatalogCache, path: str, locale: Optional[str] = None) -> KeptList:
        key = (path, locale)
        with self._guard:
            slot = cache.slot(key)
            lock = self._locks.setdefault(key, threading.Lock())
            seen = slot.failures
            serve, _ = slot.look(self._run.now())
        if serve is not None:
            return serve
        with lock:  # one load at a time; the other threads wait for its result
            with self._guard:
                serve, old = slot.look(self._run.now())
                if serve is not None:
                    return serve
                slot.raise_if_failed_since(seen)
            try:
                rows, locked = self._run(flows.catalog_whole(self._cfg, path, locale, once=old is not None))
            except Shop2TopupError as err:
                with self._guard:
                    return slot.failed(self._run.now(), old, err)
            with self._guard:
                return slot.loaded(self._run.now(), KeptList(rows, locked))

    def games(self, *, locale: Optional[str] = None, with_images: bool = False) -> List[Game]:
        if self._cache is not None:
            return flows.games_from(self._whole(self._cache, flows.GAMES_PATH, locale).rows, with_images)
        return self._run(flows.catalog_games(self._cfg, locale, with_images))

    def categories(self, *, game_id: Optional[int] = None, locale: Optional[str] = None, with_images: bool = False) -> List[Category]:
        """Categories, optionally of one game. ``locale`` has no effect here today."""
        game_id = int_id(game_id)
        if self._cache is not None and flows.can_filter(game_id):
            return flows.categories_from(self._whole(self._cache, flows.CATEGORIES_PATH).rows, game_id, with_images)
        return self._run(flows.catalog_categories(self._cfg, game_id, locale, with_images))

    def packs(self, *, category_id: Optional[int] = None, locale: Optional[str] = None, with_images: bool = False) -> List[Pack]:
        """Packs with their list price (a guide). ``price`` is None and ``prices_locked`` True when prices are hidden.

        ``with_images`` and ``locale`` have no effect on packs today (``image_url`` None, descriptions not translated).
        """
        category_id = int_id(category_id)
        if self._cache is not None and flows.can_filter(category_id):
            kept = self._whole(self._cache, flows.PACKS_PATH)
            return flows.packs_from(kept.rows, kept.locked, category_id)
        return self._run(flows.catalog_packs(self._cfg, category_id, locale, with_images))

    def price(self, pack_id: int) -> PackPrice:
        """The exact price you will be charged now. Show ``price.price`` and pass it to ``orders.buy(expected_price=...)``."""
        return self._run(flows.catalog_price(self._cfg, pack_id))

    def fields(self, category_id: int) -> List[Field]:
        """The inputs this category needs from your buyer. Build your form from them.

        ``[]`` when the category needs no input (every gift-card category): the server's ``NO_REQUIREMENTS_FOUND``.
        """
        return self._run(flows.catalog_fields(self._cfg, category_id))

    def find(self, text: str, *, type: Optional[str] = None) -> List[Pack]:
        """Packs whose name, category name or game name contains ``text`` (case- and accent-insensitive).

        Searches the kept lists: no API call while they are fresh.
        """
        if self._cache is not None:
            games = self._whole(self._cache, flows.GAMES_PATH)
            categories = self._whole(self._cache, flows.CATEGORIES_PATH)
            packs = self._whole(self._cache, flows.PACKS_PATH)
            return flows.find_in(games, categories, packs, text, type)
        return self._run(flows.catalog_find(self._cfg, text, type))


class PlayersService:
    def __init__(self, cfg: Config, run: _Runner) -> None:
        self._cfg = cfg
        self._run = run

    def check(self, *, pack_id: int, player_id: str, fields: Optional[Mapping[str, Any]] = None) -> PlayerCheck:
        """Resolve the player's name to show your buyer before payment. ``needed`` False = no player needed."""
        return self._run(flows.players_check(self._cfg, pack_id, player_id, fields))


class OrdersService:
    def __init__(self, cfg: Config, run: _Runner) -> None:
        self._cfg = cfg
        self._run = run

    def buy(
        self,
        *,
        pack_id: int,
        expected_price: Money = flows._MISSING,
        fields: Optional[Mapping[str, Any]] = None,
        quantity: int = 1,
        order_id: Optional[str] = None,
    ) -> Order:
        """Place an order (charges your wallet). Does not wait: call ``orders.wait(order.id)``.

        ``expected_price`` is required: the exact price you showed your buyer. ``order_id``: make it
        with ``new_order_id()`` and save it in your database first; calling ``buy`` again with the same
        id never charges twice (you get the existing order with ``already_existed=True``).
        """
        oid, body = flows.build_buy_body(pack_id, quantity, expected_price, fields, order_id)
        return self._run(flows.orders_buy(self._cfg, oid, body))

    def get(self, order_id: str) -> Order:
        return self._run(flows.orders_get(self._cfg, order_id))

    def get_many(self, order_ids: Sequence[str]) -> OrderBatch:
        """Up to any number of orders, 50 per HTTP call. Unknown ids come back in ``not_found``.

        The first call follows the normal retry rules; between later calls a 429 sleeps ``retry_after``
        (whatever its length) and sends the same ids again, like ``list_all`` (2 batch calls a minute).
        """
        return self._run(flows.orders_get_many(self._cfg, order_ids))

    def list(
        self,
        *,
        status: Optional[str] = None,
        from_: Any = None,
        to: Any = None,
        page: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> OrderPage:
        """One page of your orders, newest first. ``from_``/``to``: datetime or ISO text.

        Rows without an order id (prepaid-code purchases, not orders) are left out; ``total`` and the
        page numbers are the server's and still count them.
        """
        return self._run(flows.orders_list(self._cfg, status, from_, to, page, limit))

    def list_all(
        self,
        *,
        status: Optional[str] = None,
        from_: Any = None,
        to: Any = None,
        limit: int = 100,
    ) -> Iterator[Order]:
        """Every matching order, page by page (lazy). Sleeps through the 2-per-minute limit of ``GET /orders``.

        Rows without an order id are left out, as in ``list``.
        """
        page = 1
        while True:
            result, rows = self._run(
                flows.orders_list_rows(self._cfg, status, from_, to, page, limit, absorb_429=True)
            )
            for order in result.orders:
                yield order
            # A page whose rows were all left out (no order id) is not the end: stop on an empty server page.
            if rows == 0 or page >= result.total_pages:
                return
            page += 1

    def wait(
        self,
        order_id: str,
        *,
        timeout: float = WAIT_TIMEOUT,
        first_poll_delay: float = WAIT_FIRST_POLL,
        poll_interval: float = WAIT_POLL,
        on_update: Optional[OnUpdate] = None,
    ) -> Order:
        """Poll until the order is ``completed``, ``refunded`` or ``partial``.

        First check after ``first_poll_delay`` (default 2 s, 0 = at once), then every ``poll_interval``
        (default 20 s; the API allows 3 checks a minute per order). A 429 never ends the wait.
        Raises ``WAIT_TIMEOUT`` (with ``err.order`` = last seen order) when ``timeout`` runs out. The last
        read happens when the timeout comes, so the call can end up to that one read's duration after ``timeout``.
        """
        return self._run(flows.orders_wait(self._cfg, order_id, timeout, first_poll_delay, poll_interval, on_update))

    def wait_many(
        self,
        order_ids: Sequence[str],
        *,
        timeout: float = WAIT_TIMEOUT,
        first_poll_delay: float = WAIT_FIRST_POLL,
        poll_interval: float = WAIT_MANY_POLL,
        on_update: Optional[OnUpdate] = None,
    ) -> WaitManyResult:
        """Poll many orders (50 per call, one call per tick: first after ``first_poll_delay``, default 2 s,
        then every ``poll_interval``, default 30 s). Never raises on timeout: see ``result.pending``."""
        return self._run(
            flows.orders_wait_many(self._cfg, order_ids, timeout, first_poll_delay, poll_interval, on_update)
        )


class WebhooksService:
    def __init__(self, cfg: Config, clock: Callable[[], float] = time.time) -> None:
        self._cfg = cfg
        self._clock = clock

    def verify(
        self,
        raw_body: RawBody,
        signature_header: SignatureHeader,
        *,
        secret: Optional[Union[str, bytes]] = None,
        tolerance: float = DEFAULT_TOLERANCE,
        now: Any = None,
    ) -> WebhookEvent:
        """Verify on the raw body bytes. ``secret`` defaults to the client's ``webhook_secret``,
        ``now`` to the client's clock (epoch seconds)."""
        if now is None:
            now = datetime.fromtimestamp(float(self._clock()), tz=timezone.utc)
        return verify_webhook(
            raw_body,
            signature_header,
            secret=secret if secret is not None else self._cfg.webhook_secret(),
            tolerance=tolerance,
            now=now,
        )


class Shop2Topup:
    """Shop2Topup Reseller API client (synchronous, standard library only).

    ``Shop2Topup(api_key=None, *, base_url=None, timeout=30, max_retries=2, max_retry_wait=30,
    webhook_secret=None, user_agent=None, transport=None, clock=None, sleep=None)``

    The key is read from ``SHOP2TOPUP_API_KEY`` when not passed. Use it on your server only.
    """

    account: AccountService
    catalog: CatalogService
    players: PlayersService
    orders: OrdersService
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
        transport: Optional[Transport] = None,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        catalog_cache: float = DEFAULT_CATALOG_CACHE,
    ) -> None:
        self._cfg = make_config(api_key, base_url, timeout, max_retries, max_retry_wait, webhook_secret, user_agent)
        if transport is not None and not callable(transport):
            raise TypeError("transport must be a callable")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be a callable returning epoch seconds")
        if sleep is not None and not callable(sleep):
            raise TypeError("sleep must be a callable taking seconds")
        the_clock = clock or time.time  # epoch seconds: wait deadlines and the webhook default "now"
        run = _Runner(transport or UrllibTransport(), the_clock, sleep or time.sleep)
        self.account = AccountService(self._cfg, run)
        self.catalog = CatalogService(self._cfg, run, make_catalog_cache(catalog_cache))
        self.players = PlayersService(self._cfg, run)
        self.orders = OrdersService(self._cfg, run)
        self.webhooks = WebhooksService(self._cfg, the_clock)

    @staticmethod
    def new_order_id() -> str:
        """A random UUID v4. Save it with your order before calling ``orders.buy``."""
        return flows.new_order_id()

    @property
    def base_url(self) -> str:
        return self._cfg.base_url

    def close(self) -> None:
        """Nothing to release for the standard-library transport; kept for symmetry with the async client."""

    def __enter__(self) -> "Shop2Topup":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        return "Shop2Topup(key=%s.****, base_url=%r)" % (self._cfg.secret.key_id, self._cfg.base_url)

    __str__ = __repr__
