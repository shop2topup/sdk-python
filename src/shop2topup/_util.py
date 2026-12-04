"""Small pure helpers: money, times, ids, text. No I/O."""

from __future__ import annotations

import math
import re
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Mapping, Optional

SIX_PLACES = Decimal("0.000001")

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_DECIMAL_TEXT_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?"
    r"(Z|z|[+-]\d{2}(?::?\d{2})?)?)?$"
)


def new_order_id() -> str:
    """A random UUID v4 string. Store it with your own order *before* calling ``orders.buy``."""
    return str(uuid.uuid4())


def is_uuid(value: Any) -> bool:
    # fullmatch: "$" alone also matches before a trailing newline (contract 10.18)
    return isinstance(value, str) and bool(_UUID_RE.fullmatch(value))


def id_text(value: Any) -> Any:
    """A ``uuid.UUID`` becomes its text; anything else is returned as given (then checked)."""
    return str(value) if isinstance(value, uuid.UUID) else value


class Secret:
    """Holds the API key. Its ``repr``/``str`` never show the secret part."""

    __slots__ = ("_value", "_key_id")

    def __init__(self, value: str) -> None:
        self._value = value
        self._key_id = value.split(".", 1)[0] if "." in value else ""

    def reveal(self) -> str:
        return self._value

    @property
    def key_id(self) -> str:
        return self._key_id

    def scrub(self, text: str) -> str:
        """Replace the full key, and its secret half alone, in ``text`` with ``****``."""
        if not text:
            return text
        out = text.replace(self._value, "****") if self._value else text
        if "." in self._value:
            secret = self._value.split(".", 1)[1]
            if len(secret) >= 4:
                out = out.replace(secret, "****")
        return out

    def __repr__(self) -> str:
        return "Secret(%s.****)" % self._key_id

    __str__ = __repr__

    def __reduce__(self) -> Any:  # never pickle the key
        raise TypeError("the API key cannot be pickled")


class WebhookSecret:
    """Holds the client's webhook secret (``str`` or ``bytes``). Never shown by ``repr``, ``vars`` or pickle."""

    __slots__ = ("_value",)

    def __init__(self, value: Any) -> None:
        self._value = value

    def reveal(self) -> Any:
        return self._value

    def text(self) -> str:
        """The secret as text, for redaction (empty when there is none)."""
        v = self._value
        if isinstance(v, (bytes, bytearray)):
            return bytes(v).decode("utf-8", errors="replace")
        return v if isinstance(v, str) else ""

    def __repr__(self) -> str:
        return "WebhookSecret(****)" if self._value else "WebhookSecret(None)"

    __str__ = __repr__

    def __reduce__(self) -> Any:  # never pickle the secret
        raise TypeError("the webhook secret cannot be pickled")


# ---------------------------------------------------------------- money


def money(value: Any) -> Optional[Decimal]:
    """Server money -> Decimal. Strings keep their digits; numbers become six decimals.

    ``None`` stays ``None``. Anything else that is not a finite decimal raises ``ValueError``.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("money cannot be a boolean")
    if isinstance(value, Decimal):
        # A JSON number: the API parser reads it with ``parse_float=Decimal`` (exact digits, contract
        # 10.18), so fix six places here exactly as the old float path did - never via a binary float.
        if not value.is_finite():
            raise ValueError("money must be finite")
        try:
            return value.quantize(SIX_PLACES)
        except InvalidOperation:
            raise ValueError("money is out of range")
    if isinstance(value, int):
        return Decimal(value).quantize(SIX_PLACES)
    if isinstance(value, float):
        # The list endpoint sends a JSON number: go through its shortest text form,
        # never through binary arithmetic, then fix six places.
        try:
            dec = Decimal(repr(value))
        except InvalidOperation:
            raise ValueError("money is not a number")
        if not dec.is_finite():
            raise ValueError("money must be finite")
        return dec.quantize(SIX_PLACES)
    if isinstance(value, str):
        text = value.strip()
        try:
            dec = Decimal(text)
        except InvalidOperation:
            raise ValueError("money is not a decimal string")
        if not dec.is_finite():
            raise ValueError("money must be finite")
        return dec
    raise ValueError("money has an unexpected type")


def expected_price_text(value: Any) -> Optional[str]:
    """The caller's expected price as the exact text to send, or None when it is not a decimal string/Decimal."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        if not value.is_finite() or value.is_signed():
            return None
        text = format(value, "f")
        return text if _DECIMAL_TEXT_RE.fullmatch(text) else None
    if isinstance(value, str):
        # fullmatch: "1.000000\n" is refused (re's "$" also matches before a trailing newline)
        return value if _DECIMAL_TEXT_RE.fullmatch(value) else None
    return None


# ---------------------------------------------------------------- times


def parse_datetime(value: Any) -> Optional[datetime]:
    """ISO 8601 text -> aware UTC datetime. ``None`` for null or text that is not an ISO date."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str):
        return None
    m = _ISO_RE.match(value.strip())
    if not m:
        return None
    year, month, day, hh, mm, ss, frac, tz = m.groups()
    try:
        micro = 0
        if frac:
            micro = int((frac + "000000")[:6])
        dt = datetime(
            int(year), int(month), int(day),
            int(hh or 0), int(mm or 0), int(ss or 0), micro,
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None
    if tz and tz not in ("Z", "z"):
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        hours = int(digits[:2])
        minutes = int(digits[2:4]) if len(digits) >= 4 else 0
        if hours > 23 or minutes > 59:
            return None
        dt = dt - sign * timedelta(hours=hours, minutes=minutes)
    return dt


def format_datetime(value: Any) -> str:
    """datetime/date -> ISO text in UTC with ``Z``; text is passed through."""
    if isinstance(value, datetime):
        moment: datetime = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        moment = moment.astimezone(timezone.utc)
        text: str = moment.strftime("%Y-%m-%dT%H:%M:%S")
        if moment.microsecond:
            text += ".%03dZ" % (moment.microsecond // 1000)
        else:
            text += "Z"
        return text
    if isinstance(value, date):
        return value.isoformat() + "T00:00:00Z"
    return str(value)


# ---------------------------------------------------------------- text


def fold(text: Any) -> str:
    """Case- and accent-insensitive form of a name, for ``catalog.find``."""
    if not isinstance(text, str):
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.casefold()


class FieldValueError(ValueError):
    """A ``fields`` value that is not a scalar (``field`` names it; ``None`` when ``fields`` itself is wrong)."""

    def __init__(self, field: Optional[str]) -> None:
        super().__init__(field or "fields")
        self.field = field


def field_value_text(value: Any) -> Optional[str]:
    """Requirement values are always sent as strings; ``None`` = skipped. Non-scalars raise ``TypeError``."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise TypeError("not a finite number")
        return format(value, "f")
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise TypeError("not a finite number")
        return repr(value) if not value.is_integer() else str(int(value))
    raise TypeError("not a scalar")


def fields_to_strings(fields: Any) -> Dict[str, str]:
    """``fields`` -> the ``requirements`` object. Raises ``FieldValueError`` for a non-mapping or a non-scalar value."""
    out: Dict[str, str] = {}
    if fields is None:
        return out
    if not isinstance(fields, Mapping):
        raise FieldValueError(None)
    for key, value in fields.items():
        try:
            text = field_value_text(value)
        except TypeError:
            raise FieldValueError(str(key)) from None
        if text is not None:
            out[str(key)] = text
    return out


_API_KEY_RE = re.compile(r"^[\x21-\x2D\x2F-\x7E]+\.[\x21-\x2D\x2F-\x7E]+$")


def valid_api_key(key: str) -> bool:
    """``<keyId>.<secret>``: printable ASCII without spaces, exactly one dot, both parts non-empty."""
    return bool(_API_KEY_RE.match(key))


def retry_after_header(value: Optional[str], now_epoch: float) -> Optional[float]:
    """``Retry-After`` as delta-seconds or an HTTP date -> seconds, or None."""
    if value is None:
        return None
    text = value.strip()
    if re.match(r"^\d+(\.\d+)?$", text):
        num = float(text)
        return int(num) if num.is_integer() else num
    try:
        when: Optional[datetime] = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, int(math.ceil(when.timestamp() - now_epoch)))


def int_id(value: Any) -> Any:
    """Ids are integers on the wire; digit strings are converted, anything else is sent as given."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return value
