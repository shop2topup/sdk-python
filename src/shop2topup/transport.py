"""HTTP transport. The default uses only the standard library (``urllib``).

A transport is any callable::

    transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float)
        -> (status: int, headers: Mapping[str, str], body: bytes)

It returns every HTTP answer (2xx, 4xx and 5xx alike) and raises only when no
answer arrived: raise :class:`TransportTimeout` (or the built-in ``TimeoutError``
/ ``socket.timeout``) when the attempt ran past ``timeout``, anything else for a
connection failure. The async client takes the same shape as an ``async def``.
"""

from __future__ import annotations

import http.client
import socket
import urllib.error
import urllib.request
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, Tuple

__all__ = [
    "Transport",
    "AsyncTransport",
    "TransportResult",
    "TransportError",
    "TransportTimeout",
    "UrllibTransport",
    "is_timeout",
]

TransportResult = Tuple[int, Mapping[str, str], bytes]
Transport = Callable[[str, str, Dict[str, str], Optional[bytes], float], TransportResult]
AsyncTransport = Callable[[str, str, Dict[str, str], Optional[bytes], float], Awaitable[TransportResult]]


class TransportError(Exception):
    """No answer arrived (DNS, refused, reset, TLS)."""


class TransportTimeout(TransportError):
    """The attempt ran past its timeout."""


def is_timeout(exc: BaseException) -> bool:
    """True when ``exc`` (or what it wraps) is a timeout."""
    seen = 0
    cur: Optional[BaseException] = exc
    while cur is not None and seen < 5:
        if isinstance(cur, (TransportTimeout, TimeoutError, socket.timeout)):
            return True
        name = type(cur).__name__
        if "Timeout" in name:  # httpx.ReadTimeout, ConnectTimeout, ...
            return True
        if isinstance(cur, urllib.error.URLError) and isinstance(cur.reason, BaseException):
            cur = cur.reason
        else:
            cur = cur.__cause__ or cur.__context__
        seen += 1
    return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the 3xx answer is returned as it is."""

    def redirect_request(self, req: Any, fp: Any, code: Any, msg: Any, headers: Any, newurl: Any) -> None:
        return None


class UrllibTransport:
    """Default transport: ``urllib.request``, no redirects followed, honours ``timeout`` per socket operation."""

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect())

    def __call__(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        timeout: float,
    ) -> TransportResult:
        req = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
        try:
            resp = self._opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as http_err:
            # 4xx / 5xx / unfollowed 3xx: an answer, not a failure.
            try:
                data = http_err.read()
            except Exception:
                data = b""
            hdrs = {k.lower(): v for k, v in (http_err.headers or {}).items()}
            return http_err.code, hdrs, data or b""
        except urllib.error.URLError as url_err:
            if is_timeout(url_err):
                raise TransportTimeout("request timed out") from None
            raise TransportError("connection failed: %s" % _reason(url_err)) from None
        except (TimeoutError, socket.timeout):
            raise TransportTimeout("request timed out") from None
        except (OSError, http.client.HTTPException) as conn_err:
            # e.g. RemoteDisconnected: the connection closed before an answer.
            raise TransportError("connection failed: %s" % type(conn_err).__name__) from None
        try:
            with resp:
                data = resp.read()
                status = resp.status
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
        except (TimeoutError, socket.timeout):
            raise TransportTimeout("request timed out while reading") from None
        except (OSError, http.client.HTTPException) as read_err:
            raise TransportError("connection failed while reading: %s" % type(read_err).__name__) from None
        return status, hdrs, data


def _reason(err: urllib.error.URLError) -> str:
    reason = err.reason
    if isinstance(reason, BaseException):
        return type(reason).__name__
    return str(reason)[:200]
