"""Construction, headers, envelopes, money, models, error fields."""

from __future__ import annotations

import os
import pickle
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from unittest import mock

from _helpers import API_KEY, KEY_ID, KEY_SECRET, FakeTransport, fail, make_client, ok, raw

from shop2topup import ErrorCode, Shop2Topup, Shop2TopupError, TransportTimeout, new_order_id
import shop2topup


class ConstructionTests(unittest.TestCase):
    def test_bad_key_shape_is_refused_before_any_request(self) -> None:
        # fails if a malformed key reaches the network or gives another code
        for bad in ("not-a-key", "a.b.c", ".secret", "kid.", "", "   ", "kid.sec ret", "kid.sécret", "kid.\x07bell"):
            transport = FakeTransport()
            with self.assertRaises(Shop2TopupError) as ctx:
                Shop2Topup(bad, transport=transport)
            self.assertEqual(ctx.exception.code, "INVALID_API_KEY_FORMAT")
            self.assertEqual(ctx.exception.action, "FIX_INPUT")
            self.assertFalse(ctx.exception.retryable)
            self.assertEqual(transport.calls, [])
            if bad.strip():
                self.assertNotIn(bad, str(ctx.exception))

    def test_key_is_trimmed(self) -> None:
        t = FakeTransport(ok([]))
        client = Shop2Topup("  " + API_KEY + "\n", base_url="https://x.test/v1", transport=t)
        client.catalog.games()
        self.assertEqual(t.calls[0].headers["Authorization"], "Bearer " + API_KEY)

    def test_bad_non_key_options_raise_ordinary_argument_errors(self) -> None:
        # ruling 10.8: TypeError / ValueError, not Shop2TopupError
        cases = [
            ({"timeout": 0}, ValueError), ({"timeout": -1}, ValueError), ({"timeout": "30"}, TypeError),
            ({"max_retries": -1}, ValueError), ({"max_retries": 1.5}, TypeError),
            ({"max_retry_wait": -1}, ValueError), ({"base_url": "ftp://x"}, ValueError),
            ({"base_url": 5}, TypeError), ({"transport": "nope"}, TypeError),
        ]
        for kwargs, exc in cases:
            with self.assertRaises(exc, msg=repr(kwargs)):
                Shop2Topup(API_KEY, **kwargs)
        client, _ = make_client(FakeTransport())
        with self.assertRaises(ValueError):
            client.orders.wait("0b6f3c2e-6a51-4d7e-9a43-1f2d3c4b5a69", poll_interval=0)
        Shop2Topup(API_KEY, max_retry_wait=0, max_retries=0)  # zero is allowed for these

    def test_key_from_env_and_missing_key(self) -> None:
        with mock.patch.dict(os.environ, {"SHOP2TOPUP_API_KEY": API_KEY}, clear=False):
            client = Shop2Topup(transport=FakeTransport())
            self.assertIn(KEY_ID, repr(client))
        env = {k: v for k, v in os.environ.items() if k != "SHOP2TOPUP_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(Shop2TopupError) as ctx:
                Shop2Topup(transport=FakeTransport())
            self.assertEqual(ctx.exception.code, "INVALID_API_KEY_FORMAT")

    def test_base_url_trailing_slash_and_env(self) -> None:
        t = FakeTransport(ok([]))
        client = Shop2Topup(API_KEY, base_url="https://x.test/api/endpoints/v1///", transport=t)
        client.catalog.games()
        self.assertEqual(t.calls[0].url, "https://x.test/api/endpoints/v1/catalog/big-categories?for_ui=true")
        with mock.patch.dict(os.environ, {"SHOP2TOPUP_BASE_URL": "http://127.0.0.1:9/endpoints/v1/"}):
            self.assertEqual(Shop2Topup(API_KEY, transport=t).base_url, "http://127.0.0.1:9/endpoints/v1")
        env = {k: v for k, v in os.environ.items() if k != "SHOP2TOPUP_BASE_URL"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(Shop2Topup(API_KEY, transport=t).base_url, "https://shop2topup.com/api/endpoints/v1")

    def test_headers_on_get_and_post(self) -> None:
        t = FakeTransport(ok({"player_id": "1", "player_name": "A"}), ok([]))
        client, _ = make_client(t, user_agent="myshop/2.0")
        client.players.check(pack_id=999, player_id="1")
        client.catalog.games()
        post, get = t.calls
        self.assertEqual(post.method, "POST")
        self.assertEqual(post.headers["Authorization"], "Bearer " + API_KEY)
        self.assertEqual(post.headers["Accept"], "application/json")
        self.assertEqual(post.headers["Content-Type"], "application/json")
        self.assertTrue(post.headers["User-Agent"].startswith("shop2topup-python/1.1.0 (python/"))
        self.assertTrue(post.headers["User-Agent"].endswith(" myshop/2.0"))
        self.assertEqual(post.timeout, 30.0)
        self.assertEqual(get.method, "GET")
        self.assertNotIn("Content-Type", get.headers)
        self.assertIsNone(get.body)

    def test_new_order_id_is_uuid4(self) -> None:
        import uuid

        a, b = new_order_id(), Shop2Topup.new_order_id()
        self.assertNotEqual(a, b)
        self.assertEqual(uuid.UUID(a).version, 4)
        self.assertEqual(shop2topup.__version__, "1.1.0")


class KeyNeverLeaksTests(unittest.TestCase):
    def test_repr_str_vars_and_pickle(self) -> None:
        client, _ = make_client(FakeTransport())
        dumps = [repr(client), str(client), repr(vars(client)), repr(client.orders.__dict__), repr(client._cfg)]
        for text in dumps:
            self.assertNotIn(KEY_SECRET, text)
        self.assertIn(KEY_ID + ".****", repr(client))
        with self.assertRaises(TypeError):
            pickle.dumps(client._cfg.secret)

    def test_errors_never_carry_the_key(self) -> None:
        # fails if a server echo of the key, or a transport error text, reaches err text
        echo = "bad key " + API_KEY + " / " + KEY_SECRET
        t = FakeTransport(
            fail("INVALID_API_KEY", 401, message=echo),
            raw(502, "<html>" + API_KEY + "</html>"), raw(502, "<html>" + API_KEY + "</html>"),
            raw(502, "<html>" + KEY_SECRET + "</html>"),
            ConnectionResetError("reset by " + API_KEY), ConnectionResetError("x"), ConnectionResetError("x"),
        )
        client, _ = make_client(t)
        errors = []
        for _ in range(3):
            try:
                client.account.get()
            except Shop2TopupError as err:
                errors.append(err)
        self.assertEqual([e.code for e in errors], ["INVALID_API_KEY", "UNEXPECTED_RESPONSE", "CONNECTION_ERROR"])
        for err in errors:
            for text in (str(err), repr(err), err.message, repr(err.details), repr(err.args), repr(err.raw)):
                self.assertNotIn(KEY_SECRET, text)
        self.assertIn("****", errors[0].message)
        self.assertIn("<html>****</html>", errors[1].details["body"])


class EnvelopeAndModelTests(unittest.TestCase):
    def test_account_payload_under_account(self) -> None:
        body = {"success": True, "account": {"email": "partner@example.com", "wallet": "1250.500000"}}
        import json

        t = FakeTransport((200, {}, json.dumps(body).encode()))
        client, _ = make_client(t)
        acc = client.account.get()
        self.assertEqual(acc.email, "partner@example.com")
        self.assertIsInstance(acc.balance, Decimal)
        self.assertEqual(str(acc.balance), "1250.500000")
        self.assertEqual(acc.raw, body["account"])
        self.assertEqual(t.calls[0].path, "/account")

    def test_account_without_account_key_is_unexpected(self) -> None:
        client, _ = make_client(FakeTransport(ok({"email": "x", "wallet": "1.000000"})))
        with self.assertRaises(Shop2TopupError) as ctx:
            client.account.get()
        self.assertEqual(ctx.exception.code, "UNEXPECTED_RESPONSE")
        self.assertEqual(ctx.exception.status, 200)
        self.assertLessEqual(len(ctx.exception.details["body"]), 500)

    def test_games_categories_fields(self) -> None:
        t = FakeTransport(
            ok([{"id": 1, "name": "Mobile Games", "description": "d", "image_url": "https://i/1.webp"}]),
            ok([
                {"id": 12, "name": "Free Fire", "big_category_id": 1, "big_category_name": "Mobile Games",
                 "region_note": "Players from Thailand only."},
                {"id": 13, "name": "Free Fire SG", "big_category_id": 1, "big_category_name": "Mobile Games"},
            ]),
            ok([
                {"field_name": "player_id", "data_type": "text", "placeholder": "Enter player ID"},
                {"field_name": "server", "data_type": "single_select", "select_options": ["Asia", "Europe"]},
            ]),
        )
        client, _ = make_client(t, catalog_cache=0)
        games = client.catalog.games(locale="fr", with_images=True)
        cats = client.catalog.categories(game_id=1)
        fields = client.catalog.fields(12)
        self.assertEqual((games[0].id, games[0].image_url), (1, "https://i/1.webp"))
        self.assertIn("locale=fr", t.calls[0].url)
        self.assertIn("for_ui=true", t.calls[0].url)
        self.assertEqual((cats[0].game_id, cats[0].game_name), (1, "Mobile Games"))
        self.assertEqual(cats[0].region_note, "Players from Thailand only.")
        self.assertIsNone(cats[1].region_note)
        self.assertIn("bigCategoryId=1", t.calls[1].url)
        self.assertEqual(t.calls[2].path, "/catalog/category/12/requirements")
        self.assertEqual([f.name for f in fields], ["player_id", "server"])
        self.assertEqual(fields[0].options, [])
        self.assertEqual(fields[1].options, ["Asia", "Europe"])
        self.assertEqual(fields[1].type, "single_select")

    def test_fields_no_requirements_found_is_an_empty_list(self) -> None:
        # fails if a gift-card category (no inputs) makes fields() raise (10.16)
        t = FakeTransport(
            fail("NO_REQUIREMENTS_FOUND", 404, action="NONE"),
            raw(404, '{"success":false,"error":{"code":"NO_REQUIREMENTS_FOUND","message":"m"}}'),
            fail("CATEGORY_NOT_FOUND", 404),
        )
        client, _ = make_client(t)
        self.assertEqual(client.catalog.fields(10467), [])
        self.assertEqual(len(t.calls), 1)  # not retried
        self.assertEqual(client.catalog.fields(10467), [])
        with self.assertRaises(Shop2TopupError) as ctx:
            client.catalog.fields(1)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("CATEGORY_NOT_FOUND", 404))

    def test_list_price_number_becomes_six_decimal_decimal(self) -> None:
        # fails if a JSON number is kept as float or loses the six places
        pack = {"id": 999, "item_id": 999, "name": "FF 100 Diamonds", "category_id": 12, "category_name": "Free Fire",
                "price": 0.95, "in_stock": True, "product_type": "topup", "fulfillment_type": "api"}
        client, _ = make_client(FakeTransport(ok([pack])))
        packs = client.catalog.packs(category_id=12)
        p = packs[0]
        self.assertEqual(p.id, 999)
        self.assertIsInstance(p.price, Decimal)
        self.assertEqual(str(p.price), "0.950000")
        self.assertFalse(p.prices_locked)
        self.assertEqual(p.type, "topup")
        self.assertTrue(p.in_stock)
        self.assertEqual(p.raw["fulfillment_type"], "api")

    def test_prices_locked(self) -> None:
        pack = {"item_id": 999, "name": "FF", "category_id": 12, "price": None, "in_stock": True, "product_type": "topup"}
        t = FakeTransport(
            ok([pack], prices_locked=True),
            fail("RELOAD_REQUIRED", 403, action="TOP_UP"),
        )
        client, _ = make_client(t)
        packs = client.catalog.packs(category_id=12)
        self.assertIsNone(packs[0].price)
        self.assertTrue(packs[0].prices_locked)
        with self.assertRaises(Shop2TopupError) as ctx:
            client.catalog.price(999)
        self.assertEqual(ctx.exception.code, "RELOAD_REQUIRED")
        self.assertEqual(ctx.exception.action, "TOP_UP")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(len(t.calls), 2)

    def test_pack_price_money_and_time(self) -> None:
        data = {"item_id": 999, "item_name": "FF 100 Diamonds", "unit_price": "0.950000", "currency": "USD",
                "original_price": "0.990000", "discount_applied": 0.04, "pricing_level_id": None,
                "in_stock": True, "timestamp": "2024-06-15T12:00:00Z"}
        t = FakeTransport(ok(data))
        client, _ = make_client(t)
        price = client.catalog.price(999)
        self.assertEqual(t.calls[0].path, "/catalog/subcategory/999/price")
        self.assertEqual(str(price.price), "0.950000")
        self.assertEqual(str(price.list_price), "0.990000")
        self.assertEqual(str(price.discount), "0.040000")
        self.assertEqual(price.at, datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(price.at.tzinfo, timezone.utc)
        self.assertTrue(price.in_stock)

    def test_find_is_case_and_accent_insensitive_and_matches_game(self) -> None:
        t = FakeTransport(
            ok([{"id": 1, "name": "Pokémon Games"}, {"id": 2, "name": "Other"}]),
            ok([{"id": 10, "name": "Pokémon TCG", "big_category_id": 1}, {"id": 20, "name": "Shooters", "big_category_id": 2}]),
            ok([
                {"item_id": 1, "name": "Pack A", "category_id": 10, "price": 1, "in_stock": True, "product_type": "voucher"},
                {"item_id": 2, "name": "POKEMON coins", "category_id": 20, "price": 1, "in_stock": True, "product_type": "topup"},
                {"item_id": 3, "name": "Ammo", "category_id": 20, "price": 1, "in_stock": True, "product_type": "topup"},
            ]),
        )
        client, _ = make_client(t, catalog_cache=0)
        found = client.catalog.find("pokemon")
        self.assertEqual(sorted(p.id for p in found), [1, 2])
        t.add(*[ok([]), ok([]), ok([
            {"item_id": 1, "name": "Pokémon A", "category_id": 10, "price": 1, "in_stock": True, "product_type": "voucher"},
            {"item_id": 2, "name": "pokemon B", "category_id": 20, "price": 1, "in_stock": True, "product_type": "topup"},
        ])])
        only_vouchers = client.catalog.find("POKÉMON", type="voucher")
        self.assertEqual([p.id for p in only_vouchers], [1])

    def test_player_check_validated_and_not_needed(self) -> None:
        t = FakeTransport(
            ok({"player_id": "123456789", "player_name": "ProGamer99", "region": "Asia"}),
            ok({"validated": False, "reason": "NO_PLAYER_VALIDATION_REQUIRED"}),
        )
        client, _ = make_client(t)
        check = client.players.check(pack_id=999, player_id="123456789", fields={"zone_id": 42, "player_id": "ignored"})
        self.assertTrue(check.needed)
        self.assertEqual((check.player_id, check.player_name, check.region), ("123456789", "ProGamer99", "Asia"))
        self.assertEqual(t.calls[0].json(), {"sub_category_id": 999, "player_id": "123456789", "zone_id": "42"})
        skipped = client.players.check(pack_id=5, player_id="x")
        self.assertFalse(skipped.needed)
        self.assertIsNone(skipped.player_name)

    def test_order_units_codes_summary(self) -> None:
        data = {
            "order_id": "01912345-6789-7abc-8def-0123456789ae", "status": "partial", "player_id": "1", "player_name": None,
            "subcategory_name": "FF", "quantity": 2, "charged_amount": "1.900000", "currency": "USD",
            "created_at": "2024-06-15T12:00:00Z", "completed_at": None,
            "vouchers": [{"code": "XXXX", "serial_number": "SN1", "expiry_date": "2026-12-31T00:00:00Z"}],
            "sub_transactions": [
                {"id": 1, "status": "completed", "amount": "0.950000", "created_at": "2024-06-15T12:00:00Z",
                 "completed_at": "2024-06-15T12:00:05Z", "retry_count": 0,
                 "voucher_codes": [{"code": "XXXX", "serial_number": None, "expiry_date": None}]},
                {"id": 2, "status": "refunded", "amount": "0.950000", "created_at": "2024-06-15T12:00:00Z",
                 "completed_at": "2024-06-15T12:04:10Z"},
            ],
            "sub_transaction_summary": {"total": 2, "completed": 1, "failed": 0, "pending": 0, "processing": 0,
                                        "retrying": 0, "refunded": 1},
        }
        client, _ = make_client(FakeTransport(ok(data)))
        order = client.orders.get(data["order_id"])
        self.assertEqual(order.status, "partial")
        self.assertTrue(order.is_finished)
        self.assertEqual(order.charged, Decimal("1.900000"))
        self.assertEqual(order.pack_name, "FF")
        self.assertIsNone(order.finished_at)
        self.assertEqual([(u.n, u.status) for u in order.units], [(1, "completed"), (2, "refunded")])
        self.assertEqual(order.units[0].codes[0].code, "XXXX")
        self.assertEqual(order.units[1].finished_at, datetime(2024, 6, 15, 12, 4, 10, tzinfo=timezone.utc))
        self.assertEqual((order.summary.total, order.summary.completed, order.summary.pending, order.summary.refunded),
                         (2, 1, 0, 1))
        self.assertEqual(order.codes[0].serial, "SN1")
        self.assertEqual(order.codes[0].expires_at, datetime(2026, 12, 31, tzinfo=timezone.utc))
        self.assertFalse(order.already_existed)


class ErrorFieldTests(unittest.TestCase):
    def _err(self, reply: object, call: str = "buy") -> Shop2TopupError:
        client, _ = make_client(FakeTransport(reply), max_retries=0)
        with self.assertRaises(Shop2TopupError) as ctx:
            if call == "buy":
                client.orders.buy(pack_id=1, expected_price="0.950000", fields={"player_id": "1"})
            else:
                client.players.check(pack_id=1, player_id="1")
        return ctx.exception

    def test_price_increased_helpers(self) -> None:
        err = self._err(fail("PRICE_INCREASED", 400, details={"current_unit_price": "0.980000", "expected_unit_price": "0.950000"}))
        self.assertTrue(err.is_price_increased())
        self.assertEqual(err.current_price, Decimal("0.980000"))
        self.assertEqual(err.expected_price, Decimal("0.950000"))
        self.assertEqual(err.action, "FIX_INPUT")
        self.assertEqual(err.status, 400)
        self.assertIsNotNone(err.order_id)
        self.assertEqual(err.raw["error"]["code"], "PRICE_INCREASED")

    def test_insufficient_stock_max_quantity_goes_to_details(self) -> None:
        err = self._err(fail("INSUFFICIENT_STOCK", 400, max_quantity=2))
        self.assertTrue(err.is_out_of_stock())
        self.assertEqual(err.details["max_quantity"], 2)
        self.assertEqual(err.available_quantity, 2)
        self.assertIsNone(self._err(fail("OUT_OF_STOCK", 400, action="RETRY_LATER", retryable=True)).available_quantity)

    def test_quota_fields_go_to_details(self) -> None:
        err = self._err(fail("RATE_LIMIT_EXCEEDED", 429, action="RETRY_LATER", retryable=True, retry_after=5400,
                             limit=200, current=200, remaining=0, reset_at=1718496000, reset_in_seconds=5400), call="check")
        self.assertTrue(err.is_rate_limited())
        self.assertEqual(err.retry_after, 5400)
        self.assertEqual(err.status, 429)
        for key, value in {"limit": 200, "current": 200, "remaining": 0, "reset_at": 1718496000, "reset_in_seconds": 5400}.items():
            self.assertEqual(err.details[key], value)

    def test_region_mismatch_and_detail_precedence(self) -> None:
        err = self._err(fail("REGION_MISMATCH", 400, action="CHOOSE_OTHER", player_region="BR", player_name="X",
                             field="top", details={"field": "inner"}))
        self.assertEqual(err.details["player_region"], "BR")
        self.assertEqual(err.details["field"], "inner")  # error.details wins over a top-level key
        self.assertEqual(err.action, "CHOOSE_OTHER")

    def test_retry_after_from_header_when_body_has_none(self) -> None:
        status, headers, body = fail("PLAYER_CHECK_UNAVAILABLE", 503, action="RETRY_LATER", retryable=True)
        err = self._err((status, {"Retry-After": "60"}, body), call="check")
        self.assertEqual(err.retry_after, 60)

    def test_helpers(self) -> None:
        err = self._err(fail("INSUFFICIENT_BALANCE", 400, action="TOP_UP"))
        self.assertTrue(err.is_("INSUFFICIENT_BALANCE"))
        self.assertTrue(err.is_code(ErrorCode.INSUFFICIENT_BALANCE))
        self.assertTrue(err.is_insufficient_balance())
        self.assertFalse(err.is_player_not_found())
        self.assertFalse(err.is_rate_limited())
        self.assertIn("INSUFFICIENT_BALANCE", str(err))
        e2 = pickle.loads(pickle.dumps(err))
        self.assertEqual((e2.code, e2.status, e2.action), (err.code, err.status, err.action))

    def test_non_object_details_kept_under_details(self) -> None:
        err = self._err(fail("INSUFFICIENT_BALANCE", 400, action="TOP_UP", details="see panel"))
        self.assertEqual(err.details, {"details": "see panel"})

    def test_empty_player_id_maps_to_none(self) -> None:
        from _helpers import order_json

        client, _ = make_client(FakeTransport(ok(order_json(player_id="", player_name=None))))
        self.assertIsNone(client.orders.get("0b6f3c2e-6a51-4d7e-9a43-1f2d3c4b5a69").player_id)

    def test_unknown_code_passes_through(self) -> None:
        err = self._err(fail("BRAND_NEW_CODE", 400, action="CONTACT_SUPPORT"))
        self.assertEqual(err.code, "BRAND_NEW_CODE")
        self.assertEqual(err.action, "CONTACT_SUPPORT")

    # 10.15: a wrong False tells the integrator a new order_id is safe while the first order may exist
    # (a double purchase); a wrong True only costs a retry with the same id.
    def test_order_may_exist_true_when_the_call_may_have_created_an_order(self) -> None:
        cases = [
            (ConnectionResetError("reset"), "CONNECTION_ERROR", 0),
            (TransportTimeout("slow"), "TIMEOUT", 0),
            (raw(200, "<html>ok</html>"), "UNEXPECTED_RESPONSE", 200),
            (ok({"nothing": 1}, status=201), "UNEXPECTED_RESPONSE", 201),
            (raw(504, "Gateway Timeout"), "UNEXPECTED_RESPONSE", 504),
            (fail("INTERNAL_ERROR", 500, action="RETRY_LATER", retryable=True), "INTERNAL_ERROR", 500),
            (fail("PLAYER_CHECK_UNAVAILABLE", 503, action="RETRY_LATER", retryable=True), "PLAYER_CHECK_UNAVAILABLE", 503),
            (fail("SOMETHING_NEW", 409, action="CHECK_ORDER"), "SOMETHING_NEW", 409),
        ]
        for reply, code, status in cases:
            err = self._err(reply)
            self.assertEqual((err.code, err.status, err.order_may_exist), (code, status, True), code)
        dup = Shop2TopupError("DUPLICATE_ORDER", "m", action="FIX_INPUT", status=409)
        self.assertTrue(dup.order_may_exist)  # by code, whatever the action

    def test_duplicate_then_failed_read_keeps_order_may_exist_true(self) -> None:
        # the read's error is raised, but the server just said an order with this id exists
        oid = "0b6f3c2e-6a51-4d7e-9a43-1f2d3c4b5a69"
        client, _ = make_client(FakeTransport(fail("DUPLICATE_ORDER", 409, action="CHECK_ORDER"), fail("ORDER_NOT_FOUND", 404)))
        with self.assertRaises(Shop2TopupError) as ctx:
            client.orders.buy(order_id=oid, pack_id=1, expected_price="0.950000", fields={})
        err = ctx.exception
        self.assertEqual((err.code, err.status, err.order_id, err.order_may_exist), ("ORDER_NOT_FOUND", 404, oid, True))

    def test_order_may_exist_false_for_4xx_refusals_and_local_refusals(self) -> None:
        for status, code, action in [(400, "INSUFFICIENT_BALANCE", "TOP_UP"), (404, "PLAYER_NOT_FOUND", "FIX_INPUT"),
                                     (409, "OUT_OF_STOCK", "RETRY_LATER"), (409, "PRICE_INCREASED", "FIX_INPUT"),
                                     (401, "INVALID_API_KEY", "SIGN_IN"), (429, "RATE_LIMIT_EXCEEDED", "RETRY_LATER")]:
            err = self._err(fail(code, status, action=action))
            self.assertEqual((err.code, err.status, err.order_may_exist), (code, status, False), code)
        t = FakeTransport()
        client, _ = make_client(t)
        for kwargs, code in [({"pack_id": 1}, "MISSING_EXPECTED_PRICE"),
                             ({"pack_id": 1, "expected_price": "1", "quantity": 0}, "INVALID_QUANTITY"),
                             ({"pack_id": 1, "expected_price": "1", "order_id": "nope"}, "INVALID_UUID_FORMAT"),
                             ({"pack_id": 1, "expected_price": "1", "fields": {"p": [1]}}, "INVALID_PARAMETER_FORMAT")]:
            with self.assertRaises(Shop2TopupError) as ctx:
                client.orders.buy(**kwargs)  # type: ignore[arg-type]
            self.assertEqual((ctx.exception.code, ctx.exception.status, ctx.exception.order_may_exist), (code, 0, False))
        self.assertEqual(t.calls, [])
        with self.assertRaises(Shop2TopupError) as key_ctx:
            Shop2Topup("no-dot")
        self.assertFalse(key_ctx.exception.order_may_exist)
        e2 = pickle.loads(pickle.dumps(self._err(raw(502, "bad gateway"))))
        self.assertTrue(e2.order_may_exist)

    def test_action_none_and_unknown_actions_pass_through(self) -> None:
        client, _ = make_client(FakeTransport(
            fail("NO_REQUIREMENTS_FOUND", 404, action="NONE"),
            fail("INSUFFICIENT_BALANCE", 400, action="SOMETHING_NEWER"),
            raw(404, '{"success":false,"error":{"code":"NO_REQUIREMENTS_FOUND","message":"m"}}'),
        ), max_retries=0)
        with self.assertRaises(Shop2TopupError) as a:
            client.catalog.price(5)
        self.assertEqual((a.exception.code, a.exception.action, a.exception.status), ("NO_REQUIREMENTS_FOUND", "NONE", 404))
        with self.assertRaises(Shop2TopupError) as b:
            client.account.get()
        self.assertEqual(b.exception.action, "SOMETHING_NEWER")
        with self.assertRaises(Shop2TopupError) as c:
            client.catalog.price(5)
        self.assertEqual(c.exception.action, "NONE")  # no action in the body -> the catalog action (server: NONE)

    def test_non_json_body_is_unexpected_response_with_body_excerpt(self) -> None:
        err = self._err(raw(200, "<html>" + "x" * 900 + "</html>"))
        self.assertEqual(err.code, "UNEXPECTED_RESPONSE")
        self.assertEqual(err.action, "RETRY_LATER")
        self.assertTrue(err.retryable)
        self.assertEqual(err.status, 200)
        self.assertEqual(len(err.details["body"]), 500)
        self.assertIsNone(err.raw)


if __name__ == "__main__":
    unittest.main()
