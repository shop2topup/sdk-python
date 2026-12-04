"""Fakes shared by the unit tests: a scripted transport and a fake clock. No network."""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

HERE = os.path.dirname(os.path.abspath(__file__))
PY_ROOT = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(PY_ROOT)
SRC = os.path.join(PY_ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from shop2topup import Shop2Topup  # noqa: E402

# spec/ sits next to the package in the public sdk-python repo, one level up in the source repo.
SPEC_DIR = (
    os.path.join(PY_ROOT, "spec")
    if os.path.isdir(os.path.join(PY_ROOT, "spec"))
    else os.path.join(REPO_ROOT, "spec")
)

# A key shaped like the real thing; the secret half is long enough to find in any leak.
KEY_ID = "kid_test"
KEY_SECRET = "SuperSecretValue0123456789abcdef"
API_KEY = KEY_ID + "." + KEY_SECRET

ORDER_ID = "0b6f3c2e-6a51-4d7e-9a43-1f2d3c4b5a69"

Reply = Union[Tuple[int, Dict[str, str], Any], BaseException, Callable[..., Any]]


def ok(data: Any, status: int = 200, headers: Optional[Dict[str, str]] = None, **top: Any) -> Tuple[int, Dict[str, str], bytes]:
    body: Dict[str, Any] = {"success": True, "data": data}
    body.update(top)
    return status, dict(headers or {}), json.dumps(body).encode("utf-8")


def fail(
    code: str,
    status: int,
    action: str = "FIX_INPUT",
    retryable: bool = False,
    retry_after: Any = None,
    headers: Optional[Dict[str, str]] = None,
    message: Optional[str] = None,
    **extra: Any,
) -> Tuple[int, Dict[str, str], bytes]:
    err: Dict[str, Any] = {
        "code": code,
        "message": message or code.replace("_", " ").lower(),
        "action": action,
        "retryable": retryable,
        "retry_after": retry_after,
    }
    err.update(extra)
    hdrs = dict(headers or {})
    if retry_after is not None and "Retry-After" not in hdrs:
        hdrs["Retry-After"] = str(retry_after)
    return status, hdrs, json.dumps({"success": False, "error": err}).encode("utf-8")


def raw(status: int, text: str, headers: Optional[Dict[str, str]] = None) -> Tuple[int, Dict[str, str], bytes]:
    return status, dict(headers or {}), text.encode("utf-8")


def order_json(order_id: str = ORDER_ID, status: str = "pending", **extra: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "order_id": order_id,
        "status": status,
        "player_id": "123456789",
        "player_name": "ProGamer99",
        "subcategory_name": "FF 100 Diamonds",
        "quantity": 1,
        "charged_amount": "0.950000",
        "currency": "USD",
        "created_at": "2024-06-15T12:00:00Z",
        "completed_at": None if status == "pending" else "2024-06-15T12:00:05Z",
    }
    data.update(extra)
    return data


class Call:
    def __init__(self, method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float) -> None:
        self.method = method
        self.url = url
        self.headers = headers
        self.body = body
        self.timeout = timeout

    @property
    def path(self) -> str:
        return self.url.split("/endpoints/v1", 1)[-1]

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None


class FakeTransport:
    """Replays scripted replies in order. A reply may be a tuple, an exception to raise,
    or a callable ``(call) -> reply`` for routing."""

    def __init__(self, *replies: Reply) -> None:
        self.replies: List[Reply] = list(replies)
        self.calls: List[Call] = []

    def add(self, *replies: Reply) -> "FakeTransport":
        self.replies.extend(replies)
        return self

    def __call__(self, method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float) -> Any:
        call = Call(method, url, headers, body, timeout)
        self.calls.append(call)
        if not self.replies:
            raise AssertionError("unexpected HTTP call %s %s" % (method, url))
        reply = self.replies.pop(0)
        if callable(reply) and not isinstance(reply, BaseException):
            reply = reply(call)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class FakeClock:
    """Monotonic clock that only moves when the SDK sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: List[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_client(transport: FakeTransport, clock: Optional[FakeClock] = None, **options: Any) -> Tuple[Shop2Topup, FakeClock]:
    clock = clock or FakeClock()
    options.setdefault("base_url", "https://api.test/endpoints/v1")
    client = Shop2Topup(API_KEY, transport=transport, clock=clock.clock, sleep=clock.sleep, **options)
    return client, clock


def load_spec_json(name: str) -> Any:
    with open(os.path.join(SPEC_DIR, name), "r", encoding="utf-8") as fh:
        return json.load(fh)
