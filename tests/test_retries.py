"""Contract section 5: retries with a fake clock."""

from __future__ import annotations

import socket
import unittest

from _helpers import FakeTransport, fail, make_client, ok, raw

from shop2topup import Shop2TopupError, TransportTimeout

GAMES = ok([{"id": 1, "name": "G"}])


class RetryTests(unittest.TestCase):
    def test_5xx_then_success_waits_the_server_retry_after(self) -> None:
        # ruling 10.1: a 5xx with retry_after <= max_retry_wait waits the server's value
        t = FakeTransport(fail("INTERNAL_ERROR", 500, action="RETRY_LATER", retryable=True, retry_after=30), GAMES)
        client, clock = make_client(t)
        games = client.catalog.games()
        self.assertEqual(games[0].id, 1)
        self.assertEqual(len(t.calls), 2)
        self.assertEqual(len(clock.sleeps), 1)
        self.assertTrue(30.0 <= clock.sleeps[0] <= 30.25, clock.sleeps)

    def test_5xx_without_retry_after_uses_backoff(self) -> None:
        t = FakeTransport(fail("INTERNAL_ERROR", 500, action="RETRY_LATER", retryable=True), GAMES)
        client, clock = make_client(t)
        client.catalog.games()
        self.assertTrue(0.5 <= clock.sleeps[0] <= 0.75, clock.sleeps)

    def test_missing_action_and_retryable_fall_back_to_catalog_then_status(self) -> None:
        import json as _json

        def bare(code: str, status: int) -> object:
            return (status, {}, _json.dumps({"success": False, "error": {"code": code, "message": "m"}}).encode())

        for code, status, action, retryable in (
            ("INSUFFICIENT_BALANCE", 400, "TOP_UP", False),
            ("NEW_SERVER_CODE", 502, "RETRY_LATER", True),
            ("NEW_CLIENT_CODE", 400, "CONTACT_SUPPORT", False),
        ):
            client, _ = make_client(FakeTransport(bare(code, status)), max_retries=0)
            with self.assertRaises(Shop2TopupError) as ctx:
                client.catalog.games()
            self.assertEqual((ctx.exception.action, ctx.exception.retryable), (action, retryable), code)
            self.assertIsInstance(ctx.exception.details, dict)

    def test_retry_after_http_date_header(self) -> None:
        from email.utils import formatdate

        t = FakeTransport()
        client, clock = make_client(t)
        t.add(fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True,
                   headers={"Retry-After": formatdate(clock.now + 3, usegmt=True)}), GAMES)
        client.catalog.games()
        self.assertTrue(2.0 <= clock.sleeps[0] <= 4.25, clock.sleeps)

    def test_proxy_502_html_is_retried_with_doubling_backoff(self) -> None:
        t = FakeTransport(raw(502, "<html>Bad Gateway</html>"), raw(504, ""), GAMES)
        client, clock = make_client(t)
        client.catalog.games()
        self.assertEqual(len(t.calls), 3)
        self.assertTrue(0.5 <= clock.sleeps[0] <= 0.75)
        self.assertTrue(1.0 <= clock.sleeps[1] <= 1.25)

    def test_transport_failures_then_success(self) -> None:
        t = FakeTransport(ConnectionRefusedError("refused"), TransportTimeout("slow"), GAMES)
        client, clock = make_client(t)
        client.catalog.games()
        self.assertEqual(len(t.calls), 3)
        self.assertEqual(len(clock.sleeps), 2)

    def test_retries_are_bounded_by_max_retries(self) -> None:
        t = FakeTransport(socket.timeout("t"), socket.timeout("t"), socket.timeout("t"))
        client, clock = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.catalog.games()
        self.assertEqual(ctx.exception.code, "TIMEOUT")
        self.assertEqual(ctx.exception.action, "RETRY_SOON")
        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.status, 0)
        self.assertEqual(len(t.calls), 3)  # 1 + max_retries (2)
        t2 = FakeTransport(OSError("down"))
        client2, _ = make_client(t2, max_retries=0)
        with self.assertRaises(Shop2TopupError) as ctx2:
            client2.catalog.games()
        self.assertEqual(ctx2.exception.code, "CONNECTION_ERROR")
        self.assertEqual(len(t2.calls), 1)

    def test_429_with_retry_after_2_waits_then_succeeds(self) -> None:
        # fails if the SDK ignores Retry-After or gives up on a short wait
        account_body = '{"success":true,"account":{"email":"a@b.c","wallet":"1.000000"}}'  # GET /account: under "account"
        t = FakeTransport(
            fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=None,
                 headers={"Retry-After": "2"}, details={"limit": 60, "remaining": 0, "window_seconds": 60}),
            raw(200, account_body),
        )
        client, clock = make_client(t)
        acc = client.account.get()
        self.assertEqual(str(acc.balance), "1.000000")
        self.assertEqual(len(t.calls), 2)
        self.assertEqual(len(clock.sleeps), 1)
        self.assertGreaterEqual(clock.sleeps[0], 2.0)
        self.assertLessEqual(clock.sleeps[0], 2.25)

    def test_429_with_5400_throws_at_once(self) -> None:
        t = FakeTransport(fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=5400,
                               limit=200, current=200, remaining=0, reset_at=1718496000, reset_in_seconds=5400))
        client, clock = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.players.check(pack_id=1, player_id="1")
        self.assertEqual(ctx.exception.retry_after, 5400)
        self.assertEqual(len(t.calls), 1)
        self.assertEqual(clock.sleeps, [])

    def test_retry_after_above_max_retry_wait_option(self) -> None:
        t = FakeTransport(fail("PRICING_UPDATING", 409, action="RETRY_SOON", retryable=True, retry_after=30))
        client, clock = make_client(t, max_retry_wait=10)
        with self.assertRaises(Shop2TopupError):
            client.catalog.price(1)
        self.assertEqual((len(t.calls), clock.sleeps), (1, []))

    def test_player_busy_is_retried(self) -> None:
        t = FakeTransport(fail("PLAYER_BUSY", 429, action="RETRY_SOON", retryable=True, retry_after=5),
                          ok({"player_id": "1", "player_name": "A"}))
        client, clock = make_client(t)
        self.assertEqual(client.players.check(pack_id=1, player_id="1").player_name, "A")
        self.assertTrue(5.0 <= clock.sleeps[0] <= 5.25)

    def test_5xx_with_retry_after_above_max_retry_wait_throws_at_once(self) -> None:
        t = FakeTransport(fail("PLAYER_CHECK_UNAVAILABLE", 503, action="RETRY_LATER", retryable=True, retry_after=60))
        client, clock = make_client(t)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.players.check(pack_id=1, player_id="1")
        self.assertEqual((ctx.exception.code, len(t.calls), clock.sleeps), ("PLAYER_CHECK_UNAVAILABLE", 1, []))

    def test_no_retry_on_400_and_on_retryable_without_retry_after(self) -> None:
        for reply in (
            fail("MISSING_REQUIRED_FIELD", 400, details={"field": "player_id"}),
            fail("OUT_OF_STOCK", 400, action="RETRY_LATER", retryable=True),
            fail("PRODUCT_UNAVAILABLE", 409, action="RETRY_LATER", retryable=True),
            fail("PLAYER_CHECK_UNAVAILABLE", 503, action="RETRY_LATER", retryable=True, retry_after=60),
        ):
            t = FakeTransport(reply)
            client, clock = make_client(t)
            with self.assertRaises(Shop2TopupError):
                client.players.check(pack_id=1, player_id="1")
            self.assertEqual(len(t.calls), 1, reply)
            self.assertEqual(clock.sleeps, [])

    def test_identical_body_on_every_attempt(self) -> None:
        t = FakeTransport(raw(503, "busy"), ConnectionResetError("x"),
                          ok({"player_id": "1", "player_name": "A"}))
        client, _ = make_client(t)
        client.players.check(pack_id=7, player_id="1", fields={"zone_id": "z"})
        self.assertEqual(len({c.body for c in t.calls}), 1)


if __name__ == "__main__":
    unittest.main()
