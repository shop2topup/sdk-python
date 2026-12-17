"""Every call of the SDK, written once as a generator that yields effects.

A flow never touches the network or the clock itself: it yields ``Send``,
``Sleep``, ``Now`` and ``Call`` effects and the driver (sync in ``client.py``,
async in ``async_client.py``) performs them and sends the result back. So the
retry rules (contract section 5), ``orders.buy`` idempotency (3.1) and the wait
loops (3.2) exist in one place for both clients.
"""

from __future__ import annotations

import copy
import json
import random
import sys
from decimal import Decimal, DecimalException
from typing import Any, Callable, Dict, Generator, List, Optional, Sequence, Tuple, TypeVar, Union
from urllib.parse import quote, urlencode

from ._util import (
    FieldValueError,
    Secret,
    WebhookSecret,
    expected_price_text,
    fields_to_strings,
    fold,
    format_datetime,
    id_text,
    int_id,
    is_uuid,
    retry_after_header,
)
from ._util import new_order_id as new_order_id
from ._version import __version__
from .error_codes import ErrorCode
from .errors import Shop2TopupError, error_from_body, sdk_error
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

T = TypeVar("T")

DEFAULT_BASE_URL = "https://shop2topup.com/api/endpoints/v1"
BATCH_SIZE = 50

GAMES_PATH = "/catalog/big-categories"
CATEGORIES_PATH = "/catalog/categories"
PACKS_PATH = "/catalog/subcategories"


class _Required:
    """Default of ``expected_price``: shows as ``<required>`` in ``help()``; never sent."""

    def __repr__(self) -> str:
        return "<required>"


_MISSING: Any = _Required()


# ------------------------------------------------------------------ effects


class Send:
    """Perform one HTTP attempt. The driver sends back ``(status, headers, body)`` or a ``Shop2TopupError``."""

    __slots__ = ("method", "url", "headers", "body", "timeout")

    def __init__(self, method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float) -> None:
        self.method = method
        self.url = url
        self.headers = headers
        self.body = body
        self.timeout = timeout


class Sleep:
    __slots__ = ("seconds",)

    def __init__(self, seconds: float) -> None:
        self.seconds = max(0.0, float(seconds))


class Now:
    """Read the monotonic clock (seconds)."""

    __slots__ = ()


class Call:
    """Call a user callback (``on_update``); the async driver awaits it when it returns an awaitable."""

    __slots__ = ("fn", "arg")

    def __init__(self, fn: Callable[[Any], Any], arg: Any) -> None:
        self.fn = fn
        self.arg = arg


Effect = Any
Flow = Generator[Effect, Any, T]


# ------------------------------------------------------------------ config


class Config:
    """Resolved client options. Holds the key in a ``Secret`` and the webhook secret in a
    ``WebhookSecret`` so neither shows in a dump (``repr``, ``vars``, pickle)."""

    def __init__(
        self,
        secret: Secret,
        base_url: str,
        timeout: float,
        max_retries: int,
        max_retry_wait: float,
        webhook_secret: Optional[Union[str, bytes]],
        user_agent: Optional[str],
        lang: str = "python",
    ) -> None:
        self.secret = secret
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.max_retries = max(0, int(max_retries))
        self.max_retry_wait = float(max_retry_wait)
        self._webhook_secret = WebhookSecret(webhook_secret)
        runtime = "python/%d.%d.%d" % sys.version_info[:3]
        ua = "shop2topup-%s/%s (%s)" % (lang, __version__, runtime)
        if user_agent:
            ua += " " + user_agent
        self.user_agent = ua
        self.jitter: Callable[[], float] = lambda: random.random() * 0.25

    def url(self, path: str, query: Optional[Dict[str, Any]] = None) -> str:
        url = self.base_url + path
        if query:
            pairs = []
            for key, value in query.items():
                if value is None:
                    continue
                if isinstance(value, bool):
                    value = "true" if value else "false"
                pairs.append((key, str(value)))
            if pairs:
                url += "?" + urlencode(pairs)
        return url

    def headers(self, post: bool) -> Dict[str, str]:
        h = {
            "Authorization": "Bearer " + self.secret.reveal(),
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        if post:
            h["Content-Type"] = "application/json"
        return h

    def webhook_secret(self) -> Optional[Union[str, bytes]]:
        """The client's webhook secret, or None. Only ``webhooks.verify`` reads it."""
        value: Optional[Union[str, bytes]] = self._webhook_secret.reveal()
        return value

    def scrub(self, text: str) -> str:
        """Redact the API key, its secret half and the webhook secret from ``text`` (contract 10.9 / 10.18)."""
        out = self.secret.scrub(text)
        wh = self._webhook_secret.text()
        if out and len(wh) >= 4:
            out = out.replace(wh, "****")
        return out

    def __repr__(self) -> str:
        return "Config(base_url=%r, key=%r)" % (self.base_url, self.secret)

    def __reduce__(self) -> Any:  # never pickle the secrets
        raise TypeError("the client configuration cannot be pickled")


# ------------------------------------------------------------------ engine


def transport_failure(exc: BaseException, timed_out: bool) -> Shop2TopupError:
    """Map an exception raised by the transport to ``TIMEOUT`` / ``CONNECTION_ERROR`` (status 0)."""
    if timed_out:
        return sdk_error(ErrorCode.TIMEOUT, "The request timed out", status=0)
    return sdk_error(
        ErrorCode.CONNECTION_ERROR,
        "Could not reach the Shop2Topup API (%s)" % type(exc).__name__,
        status=0,
    )


def _header(headers: Any, name: str) -> Optional[str]:
    if not headers:
        return None
    try:
        items = headers.items()
    except AttributeError:
        return None
    for key, value in items:
        if isinstance(key, str) and key.lower() == name:
            return value if isinstance(value, str) else str(value)
    return None


def _unexpected(
    cfg: Config,
    status: int,
    text: str,
    message: str = "",
    retry_after: Optional[float] = None,
) -> Shop2TopupError:
    return sdk_error(
        ErrorCode.UNEXPECTED_RESPONSE,
        message or ("Unexpected response from the Shop2Topup API (HTTP %d)" % status),
        status=status,
        retry_after=retry_after,
        details={"body": cfg.scrub(text)[:500]},
    )


def _uncertain(err: Shop2TopupError) -> bool:
    """Contract 10.17: an attempt whose outcome is unknown (it may have created an order):
    transport error, ``TIMEOUT``, ``UNEXPECTED_RESPONSE``, any 5xx."""
    return (
        err.code in (ErrorCode.CONNECTION_ERROR, ErrorCode.TIMEOUT, ErrorCode.UNEXPECTED_RESPONSE)
        or err.status >= 500
    )


class Trace:
    """Filled by ``call``: ``uncertain`` becomes True once any attempt had an uncertain outcome."""

    __slots__ = ("uncertain",)

    def __init__(self) -> None:
        self.uncertain = False


def _dumps(value: Any) -> str:
    """JSON text of a parsed body for an error snippet (numbers with a fraction are ``Decimal``)."""
    try:
        return json.dumps(value, default=str)
    except (TypeError, ValueError):
        return repr(value)


def _scrub_value(cfg: Config, value: Any) -> Any:
    """``cfg.scrub`` applied to every string (keys included) of a parsed JSON value; the structure is kept.
    Used only for the body of an error (contract 10.18)."""
    if isinstance(value, str):
        return cfg.scrub(value)
    if isinstance(value, list):
        return [_scrub_value(cfg, v) for v in value]
    if isinstance(value, dict):
        return {cfg.scrub(k) if isinstance(k, str) else k: _scrub_value(cfg, v) for k, v in value.items()}
    return value


def interpret(
    cfg: Config,
    status: int,
    headers: Any,
    raw: bytes,
    now_epoch: float,
) -> Tuple[Optional[Dict[str, Any]], Optional[Shop2TopupError]]:
    """One HTTP answer -> (body, None) on success, or (None, error).

    The body is parsed from the exact text received: redaction never alters a body that is parsed into
    models (contract 10.18). The key, its secret part alone and the webhook secret are redacted only
    from what goes into an error (message, details, raw, the body snippet). JSON numbers with a
    fraction are read as ``Decimal`` (exact digits, never a binary float); a number ``Decimal`` cannot
    hold is treated like any JSON that does not parse. Any 3xx is ``UNEXPECTED_RESPONSE`` whatever its
    body (contract 10.18).
    """
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    header_retry_after = retry_after_header(_header(headers, "retry-after"), now_epoch)
    if 300 <= status < 400:
        why = "the API answered a redirect (HTTP %d), which the SDK does not follow; check base_url" % status
        return None, _unexpected(
            cfg, status, text, "Unexpected answer from the Shop2Topup API (HTTP %d): %s" % (status, why), header_retry_after
        )
    try:
        body = json.loads(text, parse_float=Decimal) if text.strip() else None
        parsed = text.strip() != ""
    except (ValueError, DecimalException):  # DecimalException: e.g. InvalidOperation on an exponent too large
        body, parsed = None, False
    if 200 <= status < 300 and isinstance(body, dict) and body.get("success") is not False:
        return body, None
    if parsed and isinstance(body, dict):
        err = error_from_body(status, _scrub_value(cfg, body), header_retry_after)
        if err is not None:
            return None, err
    why = "the JSON is not the documented shape" if parsed else "the body is not JSON"
    return None, _unexpected(
        cfg, status, text, "Unexpected answer from the Shop2Topup API (HTTP %d): %s" % (status, why), header_retry_after
    )


def retry_wait(cfg: Config, err: Shop2TopupError, attempt: int, retry_429: bool = True) -> Optional[float]:
    """Seconds to wait before retry number ``attempt`` (1-based), or None when not retried.

    Contract section 5 with the Node rulings (section 10.1):
    - inside wait / wait_many / list_all a 429 is handed back to the poll loop;
    - transport failure / TIMEOUT -> back-off 0.5 s x 2^(n-1) + jitter;
    - ``UNEXPECTED_RESPONSE`` below 500 (a 3xx, an unclassified 4xx, a 2xx without the shape) -> never (10.18),
      except a 429 with a ``Retry-After`` <= ``max_retry_wait`` (a proxy's rate limit): wait it, then retry;
    - a ``retry_after`` above ``max_retry_wait`` -> never (throw at once);
    - HTTP 5xx -> the server's ``retry_after`` when it gave one, else the back-off;
    - ``retryable`` with a ``retry_after`` -> ``retry_after`` + jitter (429 buckets, PLAYER_BUSY, PRICING_UPDATING);
    - everything else -> never.
    """
    if err.status == 429 and not retry_429:
        return None
    backoff: float = 0.5 * (2.0 ** (attempt - 1)) + cfg.jitter()
    if err.code in (ErrorCode.CONNECTION_ERROR, ErrorCode.TIMEOUT) and err.status == 0:
        return backoff
    if err.code == ErrorCode.UNEXPECTED_RESPONSE and err.status < 500 and err.status != 429:
        return None  # 10.18; a 429 with a Retry-After (a proxy's rate limit) is handled below
    if err.retry_after is not None and err.retry_after > cfg.max_retry_wait:
        return None
    if err.status >= 500:
        return float(err.retry_after) + cfg.jitter() if err.retry_after is not None else backoff
    if err.retryable and err.retry_after is not None:
        return float(err.retry_after) + cfg.jitter()
    return None


def call(
    cfg: Config,
    method: str,
    path: str,
    query: Optional[Dict[str, Any]] = None,
    body: Optional[bytes] = None,
    *,
    retry_429: bool = True,
    order_id: Optional[str] = None,
    trace: Optional[Trace] = None,
    once: bool = False,
) -> Flow[Tuple[int, Dict[str, Any]]]:
    """One API call with the retry rules (``once``: a single attempt). ``body`` is sent byte-for-byte on every attempt.

    ``trace.uncertain`` is set once any attempt had an uncertain outcome (contract 10.17).
    """
    url = cfg.url(path, query)
    headers = cfg.headers(post=body is not None or method == "POST")
    attempt = 0
    while True:
        result = yield Send(method, url, headers, body, cfg.timeout)
        if isinstance(result, Shop2TopupError):
            err = result
        else:
            status, resp_headers, raw = result
            now_epoch = yield Now()
            parsed, maybe_err = interpret(cfg, int(status), resp_headers, raw, float(now_epoch))
            if maybe_err is None and parsed is not None:
                return int(status), parsed
            assert maybe_err is not None
            err = maybe_err
        if order_id is not None:
            err.order_id = order_id
        if trace is not None and _uncertain(err):
            trace.uncertain = True
        wait = retry_wait(cfg, err, attempt + 1, retry_429) if attempt < cfg.max_retries and not once else None
        if wait is None:
            raise err
        attempt += 1
        yield Sleep(wait)


def _shape(cfg: Config, status: int, body: Any, build: Callable[[], T]) -> T:
    """Build a model; a body without the documented shape -> ``UNEXPECTED_RESPONSE``."""
    try:
        return build()
    except (ValueError, TypeError, KeyError, AttributeError):
        raise _unexpected(cfg, status, _dumps(body),
                          "The Shop2Topup API answered with an unexpected shape (HTTP %d)" % status)


def _data(body: Dict[str, Any]) -> Any:
    return body.get("data")


def _need_dict(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("expected an object")
    return value


def _need_list(value: Any) -> List[Any]:
    if not isinstance(value, list):
        raise ValueError("expected a list")
    return value


def _order(value: Any) -> Order:
    d = _need_dict(value)
    if not isinstance(d.get("order_id"), str) or not isinstance(d.get("status"), str):
        raise ValueError("order without order_id/status")
    return Order.from_api(d)


# ------------------------------------------------------------------ account / catalog


def account_get(cfg: Config) -> Flow[Account]:
    status, body = yield from call(cfg, "GET", "/account")
    return _shape(cfg, status, body, lambda: Account.from_api(_need_dict(body.get("account"))))


def catalog_whole(cfg: Config, path: str, locale: Optional[str], once: bool) -> Flow[Tuple[List[Dict[str, Any]], bool]]:
    """One whole list for the kept copy (contract 10.21): ``(rows, prices_locked)``."""
    query = {"locale": locale, "for_ui": None if path == PACKS_PATH else True}
    status, body = yield from call(cfg, "GET", path, query, once=once)
    rows = _shape(cfg, status, body, lambda: [_need_dict(r) for r in _need_list(_data(body))])
    return rows, body.get("prices_locked") is True


def games_from(rows: Sequence[Dict[str, Any]], with_images: bool) -> List[Game]:
    out = [Game.from_api(r) for r in copy.deepcopy(list(rows))]
    if not with_images:
        for g in out:
            g.image_url = None
    return out


def categories_from(rows: Sequence[Dict[str, Any]], game_id: Any, with_images: bool) -> List[Category]:
    wanted = [r for r in rows if game_id is None or int_id(r.get("big_category_id")) == game_id]
    out = [Category.from_api(r) for r in copy.deepcopy(wanted)]
    if not with_images:
        for c in out:
            c.image_url = None
    return out


def packs_from(rows: Sequence[Dict[str, Any]], locked: bool, category_id: Any) -> List[Pack]:
    wanted = [r for r in rows if category_id is None or int_id(r.get("category_id")) == category_id]
    return [Pack.from_api(r, prices_locked=locked or r.get("prices_locked") is True) for r in copy.deepcopy(wanted)]


def can_filter(value: Any) -> bool:
    """An id the server refuses is sent to it, so its error stays the same."""
    return value is None or (isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 999_999_999)


def catalog_games(cfg: Config, locale: Optional[str], with_images: bool) -> Flow[List[Game]]:
    query = {"locale": locale, "for_ui": True if with_images else None}
    status, body = yield from call(cfg, "GET", "/catalog/big-categories", query)
    return _shape(cfg, status, body, lambda: [Game.from_api(_need_dict(g)) for g in _need_list(_data(body))])


def catalog_categories(cfg: Config, game_id: Any, locale: Optional[str], with_images: bool) -> Flow[List[Category]]:
    query = {"bigCategoryId": int_id(game_id), "locale": locale, "for_ui": True if with_images else None}
    status, body = yield from call(cfg, "GET", "/catalog/categories", query)
    return _shape(cfg, status, body, lambda: [Category.from_api(_need_dict(c)) for c in _need_list(_data(body))])


def catalog_packs(cfg: Config, category_id: Any, locale: Optional[str], with_images: bool) -> Flow[List[Pack]]:
    query = {"categoryId": int_id(category_id), "locale": locale, "for_ui": True if with_images else None}
    status, body = yield from call(cfg, "GET", "/catalog/subcategories", query)

    def build() -> List[Pack]:
        top_locked = body.get("prices_locked") is True
        packs = []
        for item in _need_list(_data(body)):
            d = _need_dict(item)
            locked = top_locked or d.get("prices_locked") is True
            packs.append(Pack.from_api(d, prices_locked=locked))
        return packs

    return _shape(cfg, status, body, build)


def catalog_price(cfg: Config, pack_id: Any) -> Flow[PackPrice]:
    path = "/catalog/subcategory/%s/price" % quote(str(int_id(pack_id)), safe="")
    status, body = yield from call(cfg, "GET", path)
    return _shape(cfg, status, body, lambda: PackPrice.from_api(_need_dict(_data(body))))


def catalog_fields(cfg: Config, category_id: Any) -> Flow[List[Field]]:
    path = "/catalog/category/%s/requirements" % quote(str(int_id(category_id)), safe="")
    try:
        status, body = yield from call(cfg, "GET", path)
    except Shop2TopupError as err:
        # Contract 10.16: HTTP 404, action NONE = "this category needs no input". Only this code.
        if err.code == ErrorCode.NO_REQUIREMENTS_FOUND:
            return []
        raise
    return _shape(cfg, status, body, lambda: [Field.from_api(_need_dict(f)) for f in _need_list(_data(body))])


def catalog_find(cfg: Config, text: str, type_: Optional[str]) -> Flow[List[Pack]]:
    """Packs whose own name, category name or game name contains ``text`` (case- and accent-insensitive)."""
    games = yield from catalog_games(cfg, None, False)
    categories = yield from catalog_categories(cfg, None, None, False)
    packs = yield from catalog_packs(cfg, None, None, False)
    return find_packs(games, categories, packs, text, type_)


def find_in(games: Any, categories: Any, packs: Any, text: str, type_: Optional[str]) -> List[Pack]:
    """``find_packs`` on the kept lists. Only the packs found are copied."""
    found = find_packs(
        [Game.from_api(r) for r in games.rows],
        [Category.from_api(r) for r in categories.rows],
        [Pack.from_api(r, prices_locked=packs.locked or r.get("prices_locked") is True) for r in packs.rows],
        text,
        type_,
    )
    for p in found:
        p.raw = copy.deepcopy(p.raw)
    return found


def find_packs(
    games: Sequence[Game], categories: Sequence[Category], packs: Sequence[Pack], text: str, type_: Optional[str]
) -> List[Pack]:
    needle = fold(text).strip()
    game_names = {g.id: fold(g.name) for g in games}
    cat_names: Dict[Any, str] = {}
    cat_games: Dict[Any, str] = {}
    for c in categories:
        cat_names[c.id] = fold(c.name)
        cat_games[c.id] = game_names.get(c.game_id, "") if c.game_id is not None else ""
    out = []
    for p in packs:
        if type_ and p.type != type_:
            continue
        haystacks = (
            fold(p.name),
            fold(p.category_name) or cat_names.get(p.category_id, ""),
            cat_names.get(p.category_id, ""),
            cat_games.get(p.category_id, ""),
        )
        if not needle or any(needle in h for h in haystacks):
            out.append(p)
    return out


# ------------------------------------------------------------------ players


def check_fields(fields: Any, order_id: Optional[str] = None) -> Dict[str, str]:
    """``fields`` -> strings (local check, no HTTP). A non-scalar value -> ``INVALID_PARAMETER_FORMAT``."""
    try:
        return fields_to_strings(fields)
    except FieldValueError as bad:
        if bad.field is None:
            raise sdk_error(ErrorCode.INVALID_PARAMETER_FORMAT, "fields must be a mapping of field_name -> value",
                            order_id=order_id) from None
        raise sdk_error(
            ErrorCode.INVALID_PARAMETER_FORMAT,
            "fields[%r] must be a string or a number" % bad.field,
            details={"field": bad.field},
            order_id=order_id,
        ) from None


def check_order_id(order_id: Any) -> str:
    """A UUID string (local check, no HTTP), else ``INVALID_UUID_FORMAT``."""
    oid = id_text(order_id)
    if not is_uuid(oid):
        raise sdk_error(
            ErrorCode.INVALID_UUID_FORMAT,
            "order_id must be a UUID (xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx)",
            order_id=oid if isinstance(oid, str) else None,
        )
    return str(oid)


def check_order_ids(order_ids: Any) -> List[str]:
    """A list of order id strings (``uuid.UUID`` accepted), else ``INVALID_ORDER_IDS_FORMAT``."""
    if isinstance(order_ids, (str, bytes)) or not isinstance(order_ids, (list, tuple, set, frozenset)):
        raise sdk_error(ErrorCode.INVALID_ORDER_IDS_FORMAT, "order_ids must be a list of order id strings")
    ids = [id_text(i) for i in order_ids]
    if any(not isinstance(i, str) for i in ids):
        raise sdk_error(ErrorCode.INVALID_ORDER_IDS_FORMAT, "order_ids must be a list of order id strings")
    return ids


def players_check(cfg: Config, pack_id: Any, player_id: Any, fields: Any) -> Flow[PlayerCheck]:
    asked = "" if player_id is None else (player_id if isinstance(player_id, str) else str(player_id))
    payload: Dict[str, Any] = dict(check_fields(fields))
    payload["sub_category_id"] = int_id(pack_id)
    payload["player_id"] = asked
    raw_body = _json_bytes(payload)
    status, body = yield from call(cfg, "POST", "/player/validate", body=raw_body)
    return _shape(cfg, status, body, lambda: PlayerCheck.from_api(_need_dict(_data(body)), asked or None))


# ------------------------------------------------------------------ orders


def _json_bytes(payload: Dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def build_buy_body(
    pack_id: Any,
    quantity: Any,
    expected_price: Any,
    fields: Any,
    order_id: Any,
) -> Tuple[str, bytes]:
    """Local checks of ``orders.buy`` (no HTTP) and the exact body every attempt will send."""
    given = id_text(order_id)
    err_id = given if isinstance(given, str) else None
    price_text = expected_price_text(expected_price) if expected_price is not _MISSING else None
    if price_text is None:
        raise sdk_error(
            ErrorCode.MISSING_EXPECTED_PRICE,
            "orders.buy needs expected_price: the exact price you showed your buyer at checkout "
            "(catalog.price(pack_id).price), e.g. Decimal('0.950000') or '0.950000'",
            order_id=err_id,
        )
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
        raise sdk_error(ErrorCode.INVALID_QUANTITY, "quantity must be an integer >= 1", order_id=err_id)
    oid = new_order_id() if given is None else check_order_id(given)
    requirements = check_fields(fields, oid)  # the id buy will use, generated or the caller's
    payload: Dict[str, Any] = {
        "order_id": oid,
        "sub_category_id": int_id(pack_id),
        "quantity": quantity,
        "requirements": requirements,
        "expected_unit_price": price_text,
    }
    return oid, _json_bytes(payload)


def _looks_like_order(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("order_id"), str) and isinstance(value.get("status"), str)


def orders_buy(cfg: Config, order_id: str, body: bytes) -> Flow[Order]:
    """POST /orders/create with retries; ``DUPLICATE_ORDER`` -> the existing order, ``already_existed=True``.

    Contract 10.17 (sticky uncertainty): once an attempt had an uncertain outcome, a later refusal is
    checked with ``orders.get``: found -> that order (``already_existed=True``); not found or the read
    fails -> the refusal is raised with ``order_may_exist=True``. Every error raised here carries ``order_id``.
    """
    trace = Trace()
    try:
        status, resp = yield from call(cfg, "POST", "/orders/create", body=body, order_id=order_id, trace=trace)
    except Shop2TopupError as err:
        err.order_id = order_id
        if err.code == ErrorCode.DUPLICATE_ORDER:
            try:
                existing = yield from orders_get(cfg, order_id)
            except Shop2TopupError as read_err:
                read_err.order_id = order_id
                # The read's error is raised, but the server just said an order with this id exists.
                read_err.order_may_exist = True
                raise read_err from None
            existing.already_existed = True
            return existing
        if not (trace.uncertain and not _uncertain(err)):
            raise
        # An earlier attempt may have committed while its answer was lost, and the server checks price,
        # player and stock BEFORE its duplicate check: this refusal does not prove there is no order.
        try:
            existing = yield from orders_get(cfg, order_id)
        except Shop2TopupError:
            # Not found, or the read failed: the first attempt may still be committing.
            err.order_may_exist = True
            raise err from None
        existing.already_existed = True
        return existing

    outer = resp.get("data")
    raw: Optional[Dict[str, Any]] = None
    if isinstance(outer, dict) and _looks_like_order(outer.get("data")):
        raw = outer["data"]  # the documented double envelope
    elif _looks_like_order(outer):
        raw = outer  # if the double envelope is ever removed
    if raw is None:
        shape_err = _unexpected(cfg, status, _dumps(resp),
                                "No order at data.data; the order may exist: read it with orders.get(order_id)")
        shape_err.order_id = order_id
        raise shape_err
    found: Dict[str, Any] = raw
    try:
        order = _shape(cfg, status, resp, lambda: Order.from_api(found))
    except Shop2TopupError as map_err:
        # The order was accepted (HTTP 2xx) but cannot be mapped: keep the id so it can be read back.
        map_err.order_id = order_id
        raise
    order.already_existed = False
    return order


def orders_get(cfg: Config, order_id: Any, retry_429: bool = True) -> Flow[Order]:
    oid = check_order_id(order_id)
    try:
        status, body = yield from call(cfg, "GET", "/orders/%s" % quote(oid, safe=""), retry_429=retry_429, order_id=oid)
        return _shape(cfg, status, body, lambda: _order(_data(body)))
    except Shop2TopupError as err:
        err.order_id = oid
        raise


def _batch(cfg: Config, ids: Sequence[str], retry_429: bool = True) -> Flow[OrderBatch]:
    status, body = yield from call(cfg, "POST", "/orders/batch", body=_json_bytes({"order_ids": list(ids)}), retry_429=retry_429)

    def build() -> OrderBatch:
        data = _need_dict(_data(body))
        orders = [Order.from_api(o) for o in _need_list(data.get("orders")) if _looks_like_order(o)]
        nf = data.get("not_found")
        not_found = [x for x in nf if isinstance(x, str)] if isinstance(nf, list) else []
        return OrderBatch(orders=orders, not_found=not_found)

    return _shape(cfg, status, body, build)


def orders_get_many(cfg: Config, order_ids: Any) -> Flow[OrderBatch]:
    ids = check_order_ids(order_ids)
    orders: List[Order] = []
    not_found: List[str] = []
    for start in range(0, len(ids), BATCH_SIZE):
        chunk = ids[start:start + BATCH_SIZE]
        if start == 0:
            part = yield from _batch(cfg, chunk)  # the first chunk keeps the normal retry rules
        else:
            # Contract 10.20: after the first chunk the 2-a-minute batch limit is expected; a 429 sleeps
            # ``retry_after`` (any length) and sends the same chunk again, like ``list_all``.
            while True:
                try:
                    part = yield from _batch(cfg, chunk, retry_429=False)
                    break
                except Shop2TopupError as err:
                    if err.status != 429:
                        raise
                    yield Sleep(max(1.0, float(err.retry_after)) if err.retry_after is not None else 30.0)
        orders.extend(part.orders)
        not_found.extend(part.not_found)
    return OrderBatch(orders=orders, not_found=not_found)


def _list_query(status: Optional[str], from_: Any, to: Any, page: Optional[int], limit: Optional[int]) -> Dict[str, Any]:
    return {
        "page": page,
        "limit": limit,
        "status": status,
        "created_after": format_datetime(from_) if from_ is not None else None,
        "created_before": format_datetime(to) if to is not None else None,
    }


def orders_list(
    cfg: Config,
    status: Optional[str],
    from_: Any,
    to: Any,
    page: Optional[int],
    limit: Optional[int],
    absorb_429: bool = False,
) -> Flow[OrderPage]:
    result, _rows = yield from orders_list_rows(cfg, status, from_, to, page, limit, absorb_429)
    return result


def orders_list_rows(
    cfg: Config,
    status: Optional[str],
    from_: Any,
    to: Any,
    page: Optional[int],
    limit: Optional[int],
    absorb_429: bool = False,
) -> Flow[Tuple[OrderPage, int]]:
    """One page plus the number of rows the server sent, so ``list_all`` stops only on an empty server page."""
    query = _list_query(status, from_, to, page, limit)
    while True:
        try:
            http_status, body = yield from call(cfg, "GET", "/orders", query, retry_429=not absorb_429)
            break
        except Shop2TopupError as err:
            # list_all (ruling 10.4): GET /orders allows 2 calls a minute; a 429 sleeps and goes on.
            if not absorb_429 or err.status != 429:
                raise
            yield Sleep(max(1.0, float(err.retry_after)) if err.retry_after is not None else 30.0)

    def build() -> Tuple[OrderPage, int]:
        data = _need_dict(_data(body))
        all_rows = _need_list(data.get("orders"))
        rows = [o for o in all_rows if _looks_like_order(o)]
        # Contract 10.20: a row without an order id is a prepaid-code purchase, not an order: left out.
        # The page numbers stay the server's (which still count those rows).
        orders = [Order.from_api(o) for o in rows if o["order_id"].strip() != ""]
        pg_raw = data.get("pagination")
        pg: Dict[str, Any] = pg_raw if isinstance(pg_raw, dict) else {}

        def n(key: str, default: int) -> int:
            v = pg.get(key)
            return v if isinstance(v, int) and not isinstance(v, bool) else default

        return OrderPage(
            orders=orders,
            page=n("page", page or 1),
            limit=n("limit", limit or len(rows)),
            total=n("total", len(rows)),
            total_pages=n("totalPages", 1),
        ), len(all_rows)

    return _shape(cfg, http_status, body, build)


# ------------------------------------------------------------------ waiting


def seconds_option(name: str, value: Any, allow_zero: bool = False) -> float:
    """An option in seconds: a finite number > 0 (or >= 0). Wrong values raise ``TypeError``/``ValueError``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("%s must be a number of seconds" % name)
    num = float(value)
    if num != num or num in (float("inf"), float("-inf")) or num < 0 or (num == 0 and not allow_zero):
        raise ValueError("%s must be a %s number of seconds" % (name, "non-negative" if allow_zero else "positive"))
    return num


def _wait_options(timeout: Any, first_poll_delay: Any, poll_interval: Any) -> Tuple[float, float]:
    """(first delay, later interval) in seconds. Contract 10.14: the first check comes after ``first_poll_delay``."""
    seconds_option("timeout", timeout, allow_zero=True)
    first = seconds_option("first_poll_delay", first_poll_delay, allow_zero=True)
    return first, max(1.0, seconds_option("poll_interval", poll_interval))


def _wait_timeout(order_id: str, last: Optional[Order]) -> Shop2TopupError:
    return sdk_error(
        ErrorCode.WAIT_TIMEOUT,
        "The order is still pending after the wait timeout; it is not lost - check it later with orders.get",
        order_id=order_id,
        order=last,
    )


def orders_wait(
    cfg: Config,
    order_id: Any,
    timeout: float,
    first_poll_delay: float,
    poll_interval: float,
    on_update: Optional[Callable[[Order], Any]],
) -> Flow[Order]:
    first, poll = _wait_options(timeout, first_poll_delay, poll_interval)
    oid = check_order_id(order_id)
    start = yield Now()
    deadline = start + float(timeout)
    last: Optional[Order] = None
    last_progress: Any = _MISSING
    next_wait = first
    while True:
        now = yield Now()
        remaining = deadline - now
        if remaining <= 0:
            raise _wait_timeout(oid, last)
        yield Sleep(min(next_wait, remaining))
        next_wait = poll
        try:
            order = yield from orders_get(cfg, oid, retry_429=False)
        except Shop2TopupError as err:
            if err.status == 429:
                # Never ends the wait and is not counted as a failure.
                next_wait = max(1.0, float(err.retry_after)) if err.retry_after is not None else poll
                if err.retry_after is not None:
                    now = yield Now()
                    if now + next_wait > deadline:
                        # Contract 10.18: the server's wait reaches past the deadline -> no read at the deadline.
                        raise _wait_timeout(oid, last)
                continue
            err.order_id = oid
            raise
        progress = order._progress()
        if progress != last_progress:
            last_progress = progress
            if on_update is not None:
                yield Call(on_update, order)
        last = order
        if order.is_finished:
            return order


def orders_wait_many(
    cfg: Config,
    order_ids: Any,
    timeout: float,
    first_poll_delay: float,
    poll_interval: float,
    on_update: Optional[Callable[[Order], Any]],
) -> Flow[WaitManyResult]:
    first, poll = _wait_options(timeout, first_poll_delay, poll_interval)
    ids: List[str] = []
    seen = set()
    for oid in check_order_ids(order_ids):
        if oid not in seen:
            seen.add(oid)
            ids.append(oid)
    start = yield Now()
    deadline = start + float(timeout)
    pending: List[str] = list(ids)  # round-robin queue: a checked chunk goes to the back
    latest: Dict[str, Order] = {}
    progress: Dict[str, Any] = {}
    finished: List[Order] = []
    not_found: List[str] = []
    next_wait = first
    while pending:
        now = yield Now()
        remaining = deadline - now
        if remaining <= 0:
            break
        yield Sleep(min(next_wait, remaining))
        next_wait = poll
        chunk = pending[:BATCH_SIZE]
        try:
            batch = yield from _batch(cfg, chunk, retry_429=False)
        except Shop2TopupError as err:
            if err.status == 429:
                next_wait = max(1.0, float(err.retry_after)) if err.retry_after is not None else poll
                if err.retry_after is not None:
                    now = yield Now()
                    if now + next_wait > deadline:
                        break  # Contract 10.18: the server's wait reaches past the deadline -> stop now.
                continue
            raise
        chunk_set = set(chunk)
        done = set()
        for order in batch.orders:
            if order.id not in chunk_set or order.id in done:
                continue
            latest[order.id] = order
            p = order._progress()
            if progress.get(order.id, _MISSING) != p:
                progress[order.id] = p
                if on_update is not None:
                    yield Call(on_update, order)
            if order.is_finished:
                finished.append(order)
                done.add(order.id)
        for missing in batch.not_found:
            if missing in chunk_set and missing not in done:
                not_found.append(missing)
                done.add(missing)
        still = [i for i in chunk if i not in done]
        pending = pending[len(chunk):] + still
    # Seen but unfinished -> ``pending`` (last-seen order); never read before the timeout -> ``unchecked``.
    order_of = {i: n for n, i in enumerate(ids)}
    pending.sort(key=lambda i: order_of[i])
    pending_orders = [latest[i] for i in pending if i in latest]
    unchecked = [i for i in pending if i not in latest]
    return WaitManyResult(finished=finished, pending=pending_orders, not_found=not_found, unchecked=unchecked)
