"""The default urllib transport against a throwaway local HTTP server (port 0, closed in tearDown)."""

from __future__ import annotations

import json
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Dict, List

from _helpers import API_KEY, KEY_SECRET

from shop2topup import Shop2Topup, Shop2TopupError


class _Handler(BaseHTTPRequestHandler):
    seen: List[Dict[str, Any]] = []

    def log_message(self, *args: Any) -> None:  # keep test output clean
        return None

    def _send(self, status: int, body: bytes, headers: Dict[str, str]) -> None:
        try:
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client already gave up (timeout test)

    def do_GET(self) -> None:  # noqa: N802
        self.seen.append({"path": self.path, "auth": self.headers.get("Authorization")})
        if self.path.startswith("/v1/catalog/big-categories"):
            self._send(200, json.dumps({"success": True, "data": [{"id": 7, "name": "G"}]}).encode(),
                       {"Content-Type": "application/json"})
        elif self.path.startswith("/v1/account"):
            self._send(302, b"", {"Location": "http://evil.example/steal"})
        elif self.path.startswith("/v1/orders/"):
            self._send(404, json.dumps({"success": False, "error": {
                "code": "ORDER_NOT_FOUND", "message": "Order not found", "action": "FIX_INPUT",
                "retryable": False, "retry_after": None}}).encode(), {"Content-Type": "application/json"})
        elif self.path.startswith("/v1/catalog/subcategory/"):
            time.sleep(1.0)
            self._send(200, b"{}", {})
        else:
            self._send(500, b"oops", {})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.seen.append({"path": self.path, "body": body, "ctype": self.headers.get("Content-Type")})
        self._send(200, json.dumps({"success": True, "data": {"validated": False,
                                                             "reason": "NO_PLAYER_VALIDATION_REQUIRED"}}).encode(), {})


class UrllibTransportTests(unittest.TestCase):
    def setUp(self) -> None:
        _Handler.seen = []
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        port = self.server.server_address[1]
        self.client = Shop2Topup(API_KEY, base_url="http://127.0.0.1:%d/v1" % port, max_retries=0, timeout=0.3)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_get_and_post_round_trip(self) -> None:
        games = self.client.catalog.games()
        self.assertEqual(games[0].id, 7)
        self.assertEqual(_Handler.seen[0]["auth"], "Bearer " + API_KEY)
        check = self.client.players.check(pack_id=1, player_id="p")
        self.assertFalse(check.needed)
        self.assertEqual(_Handler.seen[1]["ctype"], "application/json")
        self.assertEqual(json.loads(_Handler.seen[1]["body"]), {"sub_category_id": 1, "player_id": "p"})

    def test_http_error_bodies_are_answers(self) -> None:
        with self.assertRaises(Shop2TopupError) as ctx:
            self.client.orders.get("0b6f3c2e-6a51-4d7e-9a43-1f2d3c4b5a69")
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("ORDER_NOT_FOUND", 404))

    def test_redirect_is_not_followed(self) -> None:
        with self.assertRaises(Shop2TopupError) as ctx:
            self.client.account.get()
        self.assertEqual(ctx.exception.code, "UNEXPECTED_RESPONSE")
        self.assertEqual(ctx.exception.status, 302)
        self.assertEqual(len(_Handler.seen), 1)

    def test_timeout(self) -> None:
        with self.assertRaises(Shop2TopupError) as ctx:
            self.client.catalog.price(1)
        self.assertEqual(ctx.exception.code, "TIMEOUT")
        self.assertEqual(ctx.exception.status, 0)


try:
    import httpx  # noqa: F401
    HAVE_HTTPX = True
except ImportError:
    HAVE_HTTPX = False


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed (optional extra 'async')")
class HttpxTransportTests(unittest.TestCase):
    """The default AsyncShop2Topup transport against the same throwaway server."""

    def setUp(self) -> None:
        _Handler.seen = []
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d/v1" % self.server.server_address[1]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_round_trip_redirect_and_timeout(self) -> None:
        import asyncio

        from shop2topup import AsyncShop2Topup

        async def go() -> Any:
            async with AsyncShop2Topup(API_KEY, base_url=self.base, max_retries=0, timeout=0.3) as client:
                games = await client.catalog.games()
                codes = []
                # the slow call goes last: the test server handles one request at a time
                for call in (client.account.get,
                             lambda: client.orders.get("0b6f3c2e-6a51-4d7e-9a43-1f2d3c4b5a69"),
                             lambda: client.catalog.price(1)):
                    try:
                        await call()
                    except Shop2TopupError as err:
                        codes.append((err.code, err.status))
                return games, codes

        games, codes = asyncio.run(go())
        self.assertEqual(games[0].id, 7)
        self.assertEqual(_Handler.seen[0]["auth"], "Bearer " + API_KEY)
        self.assertEqual(codes, [("UNEXPECTED_RESPONSE", 302), ("ORDER_NOT_FOUND", 404), ("TIMEOUT", 0)])


class ConnectionRefusedTests(unittest.TestCase):
    def test_refused_is_connection_error_without_key(self) -> None:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()  # nothing listens on this port now
        client = Shop2Topup(API_KEY, base_url="http://127.0.0.1:%d/v1" % port, max_retries=0, timeout=2)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.catalog.games()
        self.assertEqual(ctx.exception.code, "CONNECTION_ERROR")
        self.assertEqual(ctx.exception.status, 0)
        self.assertNotIn(KEY_SECRET, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
