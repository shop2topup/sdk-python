"""The one error type of the SDK."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any, Dict, Optional

from .error_codes import ErrorCode, catalog_entry

if TYPE_CHECKING:  # pragma: no cover
    from .models import Order

__all__ = ["Shop2TopupError", "ErrorCode"]

# Keys of the server's ``error`` object that are fields, not details.
_RESERVED = ("code", "message", "action", "retryable", "retry_after", "details")

# Codes that mean the request may have reached the server and created an order.
_MAY_EXIST_CODES = frozenset((
    ErrorCode.CONNECTION_ERROR,
    ErrorCode.TIMEOUT,
    ErrorCode.UNEXPECTED_RESPONSE,
    ErrorCode.DUPLICATE_ORDER,
))


def order_may_exist_for(code: str, status: int, action: Optional[str]) -> bool:
    """Contract 10.15: True when the call may have reached the server and created an order.

    Transport errors, ``TIMEOUT``, ``UNEXPECTED_RESPONSE``, any 5xx, ``DUPLICATE_ORDER``, action
    ``CHECK_ORDER``. False for any other server 4xx refusal and for refusals the SDK made before
    sending. Decided by code first: a transport error also has status 0.

    It speaks only for the call that raised it: after a crash or a restart, read the saved id first
    (``orders.get``) and never switch to a new id for that purchase just because a resumed call was
    refused. ``players.check`` never creates an order: ignore it there.
    """
    if code in _MAY_EXIST_CODES:
        return True
    if status >= 500:
        return True
    return action == "CHECK_ORDER"


class Shop2TopupError(Exception):
    """Every refusal, server-made or SDK-made.

    Branch on ``action`` (or ``code`` for the codes you care about), never on ``message``.
    ``action`` is passed through as the server sent it, ``NONE`` and newer values included.

    ``order_may_exist``: True when an order may exist for this call (network error, ``TIMEOUT``,
    ``UNEXPECTED_RESPONSE``, a 5xx, ``DUPLICATE_ORDER``, action ``CHECK_ORDER``): keep the same
    ``order_id`` and call ``buy`` again, or ``orders.get(order_id)``. False when the server refused
    with a 4xx or the SDK refused before sending: a new ``order_id`` is safe. Retrying with the same
    ``order_id`` is always safe.
    """

    code: str
    message: str
    action: Optional[str]
    retryable: bool
    retry_after: Optional[float]
    status: int
    details: Dict[str, Any]
    order_id: Optional[str]
    order: Optional["Order"]
    raw: Optional[Any]
    order_may_exist: bool

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        action: Optional[str] = None,
        retryable: bool = False,
        retry_after: Optional[float] = None,
        status: int = 0,
        details: Optional[Dict[str, Any]] = None,
        order_id: Optional[str] = None,
        order: Optional["Order"] = None,
        raw: Optional[Any] = None,
        order_may_exist: Optional[bool] = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.action = action
        self.retryable = bool(retryable)
        self.retry_after = retry_after
        self.status = status
        self.details = dict(details or {})
        self.order_id = order_id
        self.order = order
        self.raw = raw
        self.order_may_exist = (
            order_may_exist_for(code, status, action) if order_may_exist is None else bool(order_may_exist)
        )

    # ------------------------------------------------------------ helpers

    def is_(self, code: str) -> bool:
        """``err.is_("PLAYER_NOT_FOUND")`` - same as ``err.code == code``."""
        return self.code == code

    is_code = is_

    def is_insufficient_balance(self) -> bool:
        return self.code == ErrorCode.INSUFFICIENT_BALANCE

    def is_player_not_found(self) -> bool:
        return self.code == ErrorCode.PLAYER_NOT_FOUND

    def is_out_of_stock(self) -> bool:
        """``OUT_OF_STOCK`` (not enough stock for this quantity right now; there may be fewer) or
        ``INSUFFICIENT_STOCK`` (some packs only: fewer left than asked, see ``available_quantity``)."""
        return self.code in (ErrorCode.OUT_OF_STOCK, ErrorCode.INSUFFICIENT_STOCK)

    def is_price_increased(self) -> bool:
        return self.code == ErrorCode.PRICE_INCREASED

    def is_rate_limited(self) -> bool:
        return self.code == ErrorCode.RATE_LIMIT_EXCEEDED

    @property
    def current_price(self) -> Optional[Decimal]:
        """On ``PRICE_INCREASED``: the price now (``details.current_unit_price``); None when the account cannot see prices."""
        return _decimal_or_none(self.details.get("current_unit_price"))

    @property
    def expected_price(self) -> Optional[Decimal]:
        """On ``PRICE_INCREASED``: the price you sent (``details.expected_unit_price``)."""
        return _decimal_or_none(self.details.get("expected_unit_price"))

    @property
    def available_quantity(self) -> Optional[int]:
        """On ``INSUFFICIENT_STOCK``: units that can be ordered now (``details.max_quantity``)."""
        value = self.details.get("max_quantity")
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
            return int(value)  # a JSON number with a fraction part is parsed as Decimal
        return None

    # ------------------------------------------------------------ text

    def __str__(self) -> str:
        head = "%s: %s" % (self.code, self.message)
        if self.status:
            head += " (HTTP %d)" % self.status
        if self.order_id:
            head += " [order %s]" % self.order_id
        return head

    def __repr__(self) -> str:
        return (
            "Shop2TopupError(code=%r, action=%r, retryable=%r, retry_after=%r, status=%r, order_id=%r, "
            "order_may_exist=%r)"
        ) % (
            self.code, self.action, self.retryable, self.retry_after, self.status, self.order_id, self.order_may_exist,
        )

    def __reduce__(self) -> Any:
        return (_rebuild, (self.code, self.message, self.__dict__.copy()))


def _rebuild(code: str, message: str, state: Dict[str, Any]) -> "Shop2TopupError":
    err = Shop2TopupError(code, message)
    err.__dict__.update(state)
    return err


def _decimal_or_none(value: Any) -> Optional[Decimal]:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, float):
            return Decimal(repr(value))
        return Decimal(str(value))
    except Exception:
        return None


def sdk_error(code: str, message: str, **kwargs: Any) -> Shop2TopupError:
    """An SDK-made error with the action/retryable of the catalog (SDK codes first, then server codes)."""
    facts = catalog_entry(code) or {}
    kwargs.setdefault("action", facts.get("action") or "CONTACT_SUPPORT")
    kwargs.setdefault("retryable", bool(facts.get("retryable", False)))
    return Shop2TopupError(code, message, **kwargs)


def error_from_body(
    status: int,
    body: Dict[str, Any],
    header_retry_after: Optional[float],
) -> Optional[Shop2TopupError]:
    """Build the error from a server ``{"success": false, "error": {...}}`` body, or None when it has no error object."""
    err = body.get("error")
    if not isinstance(err, dict) or not isinstance(err.get("code"), str) or not err.get("code"):
        return None
    code: str = err["code"]
    entry = catalog_entry(code) or {}
    details: Dict[str, Any] = {k: v for k, v in err.items() if k not in _RESERVED}
    inner = err.get("details")
    if isinstance(inner, dict):
        details.update(inner)  # a key in error.details wins over the same key at the top level
    elif inner is not None:
        details["details"] = inner  # a non-object error.details is kept, details stays a dict
    retry_after = _seconds(err.get("retry_after"))
    if retry_after is None:
        retry_after = header_retry_after
    message = err.get("message")
    action = err.get("action")
    if not isinstance(action, str) or not action:
        action = entry.get("action") or ("RETRY_LATER" if status >= 500 else "CONTACT_SUPPORT")
    retryable = err.get("retryable")
    if not isinstance(retryable, bool):
        retryable = bool(entry["retryable"]) if "retryable" in entry else status >= 500
    return Shop2TopupError(
        code,
        message if isinstance(message, str) and message else code,
        action=action,
        retryable=retryable,
        retry_after=retry_after,
        status=status,
        details=details,
        raw=body,
    )


def _seconds(value: Any) -> Optional[float]:
    """Seconds as a number (an ``int`` when whole), or None."""
    if value is None or isinstance(value, bool):
        return None
    num: float
    if isinstance(value, (int, float, Decimal)):  # JSON fractions arrive as Decimal (parse_float)
        num = float(value)
    elif isinstance(value, str):
        try:
            num = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if num != num or num < 0 or num == float("inf"):
        return None
    return int(num) if num.is_integer() else num
