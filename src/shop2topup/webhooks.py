"""Webhook verification (contract section 7). Works without a client::

    from shop2topup import verify_webhook
    event = verify_webhook(raw_body, request_headers.get("X-Shop2Topup-Signature"),
                           secret=os.environ["SHOP2TOPUP_WEBHOOK_SECRET"])

Always pass the **raw body bytes** exactly as received - never re-serialised JSON.

The setup check sent when the URL is saved in the panel is unsigned (header ``X-Shop2Topup-Event:
webhook.test``, no ``X-Shop2Topup-Signature``): answer it 2xx and do nothing else, before calling
``verify_webhook``. Every other message is signed: verify it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, DecimalException
from typing import Any, Optional, Sequence, Union

from ._util import parse_datetime
from .error_codes import ErrorCode
from .errors import sdk_error
from .models import Order, WebhookEvent

__all__ = ["verify_webhook", "SIGNATURE_HEADER", "EVENT_HEADER", "DEFAULT_TOLERANCE"]

SIGNATURE_HEADER = "X-Shop2Topup-Signature"
EVENT_HEADER = "X-Shop2Topup-Event"
DEFAULT_TOLERANCE = 300

_SIG_RE = re.compile(r"^sha256=([0-9a-fA-F]{64})$")
# A full ISO instant with a time and a zone (same rule as the Node reference).
_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$")

RawBody = Union[bytes, bytearray, memoryview, str]
SignatureHeader = Union[str, Sequence[str], None]


def _now(now: Any) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        return datetime.fromtimestamp(float(now), tz=timezone.utc)
    if isinstance(now, str):
        parsed = parse_datetime(now)
        if parsed is not None:
            return parsed
    raise TypeError("now must be a datetime, a Unix timestamp (seconds) or an ISO string")


def _invalid_signature(why: str) -> Exception:
    return sdk_error(ErrorCode.WEBHOOK_SIGNATURE_INVALID, "Webhook signature is not valid: %s" % why)


def _invalid_payload(why: str) -> Exception:
    return sdk_error(
        ErrorCode.WEBHOOK_PAYLOAD_INVALID, "Webhook body is signed correctly but is not a Shop2Topup event: %s" % why
    )


def verify_webhook(
    raw_body: RawBody,
    signature_header: SignatureHeader,
    *,
    secret: Optional[Union[str, bytes]] = None,
    tolerance: float = DEFAULT_TOLERANCE,
    now: Any = None,
) -> WebhookEvent:
    """Check a webhook's HMAC-SHA256 signature and age, then return the event.

    ``raw_body``: the request body bytes (or text) exactly as received. ``signature_header``: the
    ``X-Shop2Topup-Signature`` value (a one-element list is accepted). ``now``: a datetime or epoch
    seconds, default the current time. Raises ``Shop2TopupError`` with ``WEBHOOK_SECRET_MISSING``,
    ``WEBHOOK_SIGNATURE_INVALID``, ``WEBHOOK_PAYLOAD_INVALID`` or ``WEBHOOK_TIMESTAMP_TOO_OLD``.
    ``tolerance=0`` turns the age check off (do not do that in production).
    """
    # 1. secret
    if not isinstance(secret, (str, bytes)) or len(secret) == 0:
        raise sdk_error(ErrorCode.WEBHOOK_SECRET_MISSING, "No webhook secret: pass secret= or set webhook_secret on the client")
    key = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)

    # 2. header shape
    header: Optional[str] = None
    if isinstance(signature_header, str):
        header = signature_header
    elif isinstance(signature_header, (list, tuple)) and len(signature_header) == 1 and isinstance(signature_header[0], str):
        header = signature_header[0]
    if header is None or not header.strip():
        raise _invalid_signature("the %s header is missing" % SIGNATURE_HEADER)
    match = _SIG_RE.match(header.strip())
    if not match:
        raise _invalid_signature("the header is not sha256=<64 hex characters>")

    # 3. HMAC over the raw bytes, constant-time compare
    if isinstance(raw_body, str):
        body = raw_body.encode("utf-8")
    elif isinstance(raw_body, (bytes, bytearray, memoryview)):
        body = bytes(raw_body)
    else:
        raise _invalid_signature("the body must be the raw request body (bytes or str), not a parsed object")
    expected = hmac.new(key, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, match.group(1).lower()):
        raise _invalid_signature("HMAC mismatch (wrong secret, or the body was changed or re-serialised)")

    # 4. payload. Numbers with a fraction are Decimal (every digit kept, like the HTTP responses);
    # a number Decimal cannot hold (InvalidOperation) is a payload that does not parse.
    try:
        payload = json.loads(body.decode("utf-8"), parse_float=Decimal)
    except (UnicodeDecodeError, ValueError, DecimalException):
        raise _invalid_payload("the body is not JSON") from None
    if not isinstance(payload, dict):
        raise _invalid_payload("the body is not a JSON object")
    event_type = payload.get("event")
    if not isinstance(event_type, str) or not event_type:
        raise _invalid_payload("`event` is missing")
    stamp = payload.get("timestamp")
    sent_at = parse_datetime(stamp) if isinstance(stamp, str) and _ISO_RE.match(stamp) else None
    if sent_at is None:
        raise _invalid_payload("`timestamp` is not an ISO date")

    # 5. age
    if tolerance and tolerance > 0:
        age = abs((_now(now) - sent_at).total_seconds())
        if age > float(tolerance):
            raise sdk_error(
                ErrorCode.WEBHOOK_TIMESTAMP_TOO_OLD,
                "Webhook timestamp is %d s away from now (tolerance %d s): replayed, or the server clock is off"
                % (round(age), tolerance),
            )

    # 6. event
    data = payload.get("data")
    order: Optional[Order] = None
    message: Optional[str] = None
    if isinstance(data, dict):
        if isinstance(data.get("message"), str):
            message = data["message"]
        if event_type.startswith("order."):
            try:
                order = Order.from_api(data)
            except (ValueError, TypeError) as exc:
                raise _invalid_payload("the order data is malformed (%s)" % exc) from None
    return WebhookEvent(type=event_type, sent_at=sent_at, order=order, message=message, raw=payload)
