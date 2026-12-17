"""Typed models. Money is ``Decimal``, times are aware UTC ``datetime``, and every
model keeps the server's object untouched in ``raw``."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from ._util import money, parse_datetime

__all__ = [
    "Account",
    "Game",
    "Category",
    "Pack",
    "PackPrice",
    "Field",
    "PlayerCheck",
    "Code",
    "Unit",
    "Summary",
    "Order",
    "OrderBatch",
    "OrderPage",
    "WaitManyResult",
    "WebhookEvent",
    "FINISHED_STATUSES",
]

FINISHED_STATUSES = ("completed", "refunded", "partial")


def _str(value: Any) -> Optional[str]:
    return value if isinstance(value, str) else None


def _nonempty(value: Any) -> Optional[str]:
    """Text, with an empty string mapped to None (``player_id: ""`` on gift-card orders)."""
    return value if isinstance(value, str) and value != "" else None


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        return int(value)  # a JSON number written with a fraction part is parsed as Decimal
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _bool(value: Any) -> bool:
    return value is True


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


@dataclass
class Account:
    email: str
    balance: Decimal
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Account":
        balance = money(raw.get("wallet"))
        if balance is None:
            raise ValueError("account has no wallet")
        return cls(email=_str(raw.get("email")) or "", balance=balance, raw=raw)


@dataclass
class Game:
    id: int
    name: str
    description: Optional[str] = None
    image_url: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Game":
        return cls(
            id=_int(raw.get("id")) or 0,
            name=_str(raw.get("name")) or "",
            description=_str(raw.get("description")),
            image_url=_str(raw.get("image_url")),
            raw=raw,
        )


@dataclass
class Category:
    id: int
    name: str
    description: Optional[str] = None
    image_url: Optional[str] = None
    game_id: Optional[int] = None
    game_name: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)
    # Who can order from this category (countries, account or edition, sign-in needs), in plain
    # English; None when none is written. Last, so positional construction stays as in 1.0.
    region_note: Optional[str] = None

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Category":
        return cls(
            id=_int(raw.get("id")) or 0,
            name=_str(raw.get("name")) or "",
            description=_str(raw.get("description")),
            image_url=_str(raw.get("image_url")),
            game_id=_int(raw.get("big_category_id")),
            game_name=_str(raw.get("big_category_name")),
            raw=raw,
            region_note=_str(raw.get("region_note")),
        )


@dataclass
class Pack:
    """A buyable pack (API: subcategory).

    ``price`` is the list price formatted to six decimals - a guide, refreshed often.
    ``catalog.price(pack.id)`` is the exact price you will be charged. ``price`` is
    ``None`` and ``prices_locked`` is ``True`` when your account's prices are hidden.
    """

    id: int
    name: str
    description: Optional[str] = None
    image_url: Optional[str] = None
    category_id: Optional[int] = None
    category_name: Optional[str] = None
    type: str = "topup"
    in_stock: bool = False
    price: Optional[Decimal] = None
    prices_locked: bool = False
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any], prices_locked: bool = False) -> "Pack":
        pack_id = _int(raw.get("item_id"))
        if pack_id is None:
            pack_id = _int(raw.get("id")) or 0
        price = None if prices_locked else money(raw.get("price"))
        return cls(
            id=pack_id,
            name=_str(raw.get("name")) or "",
            description=_str(raw.get("description")),
            image_url=_str(raw.get("image_url")),
            category_id=_int(raw.get("category_id")),
            category_name=_str(raw.get("category_name")),
            type=_str(raw.get("product_type")) or "topup",
            in_stock=_bool(raw.get("in_stock")),
            price=price,
            prices_locked=prices_locked,
            raw=raw,
        )


@dataclass
class PackPrice:
    """The exact price of one pack for your account right now. Pass ``price`` as ``expected_price``."""

    pack_id: int
    price: Decimal
    pack_name: Optional[str] = None
    list_price: Optional[Decimal] = None
    discount: Optional[Decimal] = None
    in_stock: bool = False
    at: Optional[datetime] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "PackPrice":
        price = money(raw.get("unit_price"))
        if price is None:
            raise ValueError("price has no unit_price")
        return cls(
            pack_id=_int(raw.get("item_id")) or 0,
            pack_name=_str(raw.get("item_name")),
            price=price,
            list_price=money(raw.get("original_price")),
            discount=money(raw.get("discount_applied")),
            in_stock=_bool(raw.get("in_stock")),
            at=parse_datetime(raw.get("timestamp")),
            raw=raw,
        )


@dataclass
class Field:
    """One input a category needs (``player_id``, ``zone_id``, ``server``...)."""

    name: str
    type: str
    placeholder: Optional[str] = None
    options: List[str] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Field":
        opts = raw.get("select_options")
        return cls(
            name=_str(raw.get("field_name")) or "",
            type=_str(raw.get("data_type")) or "text",
            placeholder=_str(raw.get("placeholder")),
            options=[str(o) for o in opts] if isinstance(opts, list) else [],
            raw=raw,
        )


@dataclass
class PlayerCheck:
    """``needed`` is False when the pack needs no player (most gift cards): a success, go to ``buy``."""

    needed: bool
    player_id: Optional[str] = None
    player_name: Optional[str] = None
    region: Optional[str] = None
    zone_id: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any], asked_player_id: Optional[str] = None) -> "PlayerCheck":
        if raw.get("validated") is False and raw.get("reason") == "NO_PLAYER_VALIDATION_REQUIRED":
            return cls(needed=False, raw=raw)
        return cls(
            needed=True,
            player_id=_nonempty(raw.get("player_id")) or asked_player_id,
            player_name=_nonempty(raw.get("player_name")),
            region=_nonempty(raw.get("region")),
            zone_id=_nonempty(raw.get("zone_id")),
            raw=raw,
        )


@dataclass
class Code:
    """A gift-card code. Treat it like cash."""

    code: str
    serial: Optional[str] = None
    expires_at: Optional[datetime] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Code":
        return cls(
            code=_str(raw.get("code")) or "",
            serial=_str(raw.get("serial_number")),
            expires_at=parse_datetime(raw.get("expiry_date")),
            raw=raw,
        )


def _codes(value: Any) -> List[Code]:
    if not isinstance(value, list):
        return []
    return [Code.from_api(v) for v in value if isinstance(v, dict)]


@dataclass
class Unit:
    """One of the ``quantity`` deliveries of an order (``n`` = 1..quantity)."""

    n: int
    status: str
    amount: Optional[Decimal] = None
    player_id: Optional[str] = None
    player_name: Optional[str] = None
    created_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    codes: List[Code] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Unit":
        return cls(
            n=_int(raw.get("id")) or 0,
            status=_str(raw.get("status")) or "",
            amount=money(raw.get("amount")),
            player_id=_nonempty(raw.get("player_id")),
            player_name=_str(raw.get("player_name")),
            created_at=parse_datetime(raw.get("created_at")),
            finished_at=parse_datetime(raw.get("completed_at")),
            codes=_codes(raw.get("voucher_codes")),
            raw=raw,
        )


@dataclass
class Summary:
    """Unit counts: ``completed + pending + refunded == total``."""

    total: int
    completed: int
    pending: int
    refunded: int
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Summary":
        return cls(
            total=_int(raw.get("total")) or 0,
            completed=_int(raw.get("completed")) or 0,
            pending=_int(raw.get("pending")) or 0,
            refunded=_int(raw.get("refunded")) or 0,
            raw=raw,
        )


@dataclass
class Order:
    """An order. ``status``: ``pending`` (keep waiting), ``completed``, ``refunded``, ``partial``.

    ``codes``: when ``completed``, all the order's codes. On ``partial``, gift cards from stock have their
    delivered codes in ``codes``; packs delivered per unit (top-ups, and some gift-card packs) have them in
    each unit's ``codes``. Collect from both; do not decide from the pack type. ``units`` is empty for gift
    cards from stock.
    """

    id: str
    status: str
    quantity: int = 1
    charged: Optional[Decimal] = None
    currency: Optional[str] = None
    player_id: Optional[str] = None
    player_name: Optional[str] = None
    pack_name: Optional[str] = None
    created_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    codes: List[Code] = field(default_factory=list)
    units: List[Unit] = field(default_factory=list)
    summary: Optional[Summary] = None
    already_existed: bool = False
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def is_finished(self) -> bool:
        """True once the status is anything but ``pending``."""
        return self.status != "pending"

    @classmethod
    def from_api(cls, raw: Dict[str, Any]) -> "Order":
        units_raw = raw.get("sub_transactions")
        summary_raw = raw.get("sub_transaction_summary")
        return cls(
            id=_str(raw.get("order_id")) or "",
            status=_str(raw.get("status")) or "",
            quantity=_int(raw.get("quantity")) or 0,
            charged=money(raw.get("charged_amount")),
            currency=_str(raw.get("currency")),
            player_id=_nonempty(raw.get("player_id")),
            player_name=_str(raw.get("player_name")),
            pack_name=_str(raw.get("subcategory_name")),
            created_at=parse_datetime(raw.get("created_at")),
            finished_at=parse_datetime(raw.get("completed_at")),
            codes=_codes(raw.get("vouchers")),
            units=[Unit.from_api(u) for u in units_raw if isinstance(u, dict)] if isinstance(units_raw, list) else [],
            summary=Summary.from_api(summary_raw) if isinstance(summary_raw, dict) else None,
            raw=raw,
        )

    def _progress(self) -> Any:
        """What ``on_update`` watches: status and unit counts."""
        s = self.summary
        counts = (s.total, s.completed, s.pending, s.refunded) if s else None
        unit_states = tuple(u.status for u in self.units)
        return (self.status, counts, unit_states, len(self.codes))


@dataclass
class OrderBatch:
    """Result of ``orders.get_many``."""

    orders: List[Order]
    not_found: List[str]


@dataclass
class OrderPage:
    """One page of ``orders.list``."""

    orders: List[Order]
    page: int
    limit: int
    total: int
    total_pages: int


@dataclass
class WaitManyResult:
    """Result of ``orders.wait_many``.

    ``pending``: orders seen but not finished when time ran out (their last-seen state);
    ``unchecked``: ids never read before the timeout; ``not_found``: ids the server does not know.
    """

    finished: List[Order]
    pending: List[Order]
    not_found: List[str]
    unchecked: List[str] = field(default_factory=list)


@dataclass
class WebhookEvent:
    """A verified webhook message. ``order`` is set for ``order.*`` events, ``None`` for ``webhook.test``.

    Top-ups: one event per unit delivered or refunded. Gift cards: one event when the order settles
    (``order.refunded`` also for ``partial``). Read ``order.status``, the whole order's status.
    """

    type: str
    sent_at: datetime
    order: Optional[Order] = None
    message: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)
