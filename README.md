# Shop2Topup Python SDK

[![PyPI](https://img.shields.io/pypi/v/shop2topup)](https://pypi.org/project/shop2topup/) [![license: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/shop2topup/sdk-python/blob/main/LICENSE)

**Docs:** [Python SDK page](https://shop2topup.com/en/reseller-api/docs/sdk-python) · [Integration guide](https://shop2topup.com/en/reseller-api/docs/sdk-guide) · [FAQ](https://shop2topup.com/en/reseller-api/docs/sdk-faq) · [Build with AI](https://shop2topup.com/en/reseller-api/docs/build-with-ai) · [API reference](https://shop2topup.com/en/reseller-api/docs)

Sell game top-ups and gift cards from your own shop, paid from your Shop2Topup wallet.
Python 3.9+, no runtime dependencies, fully typed.

```bash
pip install shop2topup            # sync client, standard library only
pip install "shop2topup[async]"   # adds httpx for AsyncShop2Topup
```

The whole flow, every rule and the error table are in the [integration guide](https://github.com/shop2topup/sdk-python/blob/main/GUIDE.md) and the [FAQ](https://github.com/shop2topup/sdk-python/blob/main/FAQ.md); both files ship in the source distribution next to this README and inside the installed package (`site-packages/shop2topup/GUIDE.md`, `FAQ.md`). AI coding tools: read [AGENTS.md](https://github.com/shop2topup/sdk-python/blob/main/AGENTS.md), installed as `site-packages/shop2topup/AGENTS.md`.

`Shop2Topup()` reads `SHOP2TOPUP_API_KEY` and `SHOP2TOPUP_BASE_URL` from the environment. Without `SHOP2TOPUP_BASE_URL` it talks to **production** (`https://shop2topup.com/api/endpoints/v1`): real orders, real money.

## Quick start

```python
import os, uuid
from shop2topup import Shop2Topup

s2t = Shop2Topup(api_key=os.environ["SHOP2TOPUP_API_KEY"])

price = s2t.catalog.price(pack_id)                # show price.price at checkout
player = s2t.players.check(pack_id=pack_id, player_id="123456789")   # top-ups: show player.player_name
order_id = str(uuid.uuid4())                      # save it in your DB first
order = s2t.orders.buy(order_id=order_id, pack_id=pack_id, quantity=1,
                       expected_price=price.price, fields={"player_id": "123456789"})
done = s2t.orders.wait(order.id, timeout=120)
```

`shop2topup.new_order_id()` makes the same kind of id as `str(uuid.uuid4())`.

Gift cards (`pack.type == "voucher"`) need no player: skip `players.check` and send `fields={}` (`catalog.fields` returns `[]` for their category).

**Codes.** When an order is `completed`, all its codes are in `order.codes`. On `partial`, gift cards from stock have their delivered codes in `order.codes`; packs delivered per unit (top-ups, and some gift-card packs) have them in each unit's `codes` (`order.units[i].codes`). Collect from both; do not decide from the pack type.

- Money is `decimal.Decimal` (`price.price`, `order.charged`, `account.balance`). Never a float.
- `expected_price` is required: the exact `catalog.price(pack_id).price` you showed your buyer (`pack.price` in lists is a browsing guide). If our price went up, the order is refused with `PRICE_INCREASED` and nothing is charged; `err.current_price` is the new price when your account can see prices (`None` when it cannot, e.g. prices locked).
- Save `order_id` before `buy`. If the network drops, call `buy` again with the **same** id: you get the existing order back (`order.already_existed is True`), never a second charge. The SDK already retries network errors with the same id on its own.
- **When may I use a new `order_id`?** Retrying with the same `order_id` is always safe. Make a new one only when `err.order_may_exist` is `False` (the server refused with a 4xx such as `INSUFFICIENT_BALANCE`, or the SDK refused before sending). When it is `True` (network error, `TIMEOUT`, a 5xx, `CHECK_ORDER`), keep the id and call `buy` again later, or `orders.get(order_id)`.
- **Crash recovery.** `order_may_exist` speaks only for the call that raised it. After a crash or a restart, resume with the saved order id: read it first (`orders.get(saved_id)`). Found: that is your order. `ORDER_NOT_FOUND`: call `buy` again with the same saved id. Never switch to a new id for that purchase just because a resumed call was refused (`PRICE_INCREASED`, `OUT_OF_STOCK`...): such a refusal does not prove the earlier attempt made no order.

## Waiting

`orders.wait(order_id)` checks after 2 s (`first_poll_delay`), then every 20 s (`poll_interval`; the API allows 3 checks a minute per order) and returns when the order is `completed`, `refunded` or `partial`; after `timeout` (default 10 min) it raises `WAIT_TIMEOUT` with the last seen order in `err.order`. Its last read happens when the `timeout` comes, so it can return (or raise) up to that one read's own duration after `timeout`.

A top-up that fails at the supplier stays `pending` until it is refunded automatically; this can take from under an hour to several hours. There is no "failed" status: money is either delivered or back in your wallet. So:

1. After `buy`, `s2t.orders.wait(order.id, timeout=120)` while the buyer is on the page: most orders finish here.
2. On `WAIT_TIMEOUT` tell the buyer "processing" and keep the order `pending` in your database.
3. A webhook updates it when it finishes (top-ups and gift cards).
4. A scheduled job (every few minutes) calls `orders.get_many(ids)` for orders still `pending`: this catches webhooks that were lost while your server was down. `get_many` takes any number of ids: 50 per call, and between its calls it sleeps through the 2-calls-a-minute limit.

`orders.wait_many(ids)` polls up to 50 orders per call (first after 2 s, then every 30 s) and never raises on timeout.

## Errors

Every refusal is one exception, `Shop2TopupError`, with `code`, `message`, `action` (also `NONE`, or a newer value passed through unchanged), `retryable`, `retry_after`, `status` (HTTP; 0 when no answer came back or the SDK refused before sending), `details`, `order_id`, `order`, `order_may_exist` and `raw`. Branch on `err.action`, never on `err.message`:

```python
from shop2topup import Shop2TopupError

try:
    order = s2t.orders.buy(order_id=order_id, pack_id=pack_id,
                           expected_price=shown_price, fields=fields)
except Shop2TopupError as err:
    if err.is_price_increased():
        ask_buyer_again(new_price=err.current_price)          # Decimal
    elif err.action == "TOP_UP":
        alert_ops("reload the Shop2Topup wallet")
    elif err.action == "FIX_INPUT":                          # also INVALID_API_KEY (401): wrong or replaced key
        show_form_error(err.code, err.details.get("field"))
    elif err.action == "CHOOSE_OTHER":
        suggest_other_pack(err.details.get("player_region"))
    elif err.action in ("RETRY_SOON", "RETRY_LATER"):
        retry_later(after=err.retry_after)                     # seconds or None
    elif err.action == "CHECK_ORDER":
        s2t.orders.get(order_id)                               # the order may exist
    else:                                                      # CONTACT_SUPPORT
        raise
    # a new order_id only when err.order_may_exist is False, and never for a resumed purchase (Crash recovery)
```

Helpers: `err.is_("PLAYER_NOT_FOUND")`, `is_insufficient_balance()`, `is_player_not_found()`, `is_out_of_stock()`, `is_price_increased()` (with `err.current_price` / `err.expected_price`), `is_rate_limited()`. Every code is a constant in `shop2topup.ErrorCode`.

- `OUT_OF_STOCK`: not enough stock for this quantity right now (there may be fewer); try fewer, later, or another pack. `INSUFFICIENT_STOCK` (some packs only): fewer left than asked, `err.available_quantity` says how many.
- Action `SIGN_IN` is not sent by the API today: a wrong or revoked key is `INVALID_API_KEY` (HTTP 401, action `FIX_INPUT`).
- `players.check` never creates an order: ignore `order_may_exist` there. Its daily quota is per account and pack (the 429 gives the limit and the reset time).

The SDK retries by itself, up to 2 more times (`max_retries`): network errors and timeouts (short back-off), 5xx answers (the server's `retry_after` when it gives one, else the back-off), and an error that asks for a wait up to `max_retry_wait` (30 s): a short 429, `PLAYER_BUSY`, a `409 PRICING_UPDATING`. A longer wait is never slept through: the error is raised at once (a `503 PLAYER_CHECK_UNAVAILABLE` asking for 60 s, the daily player-check quota). Anything else is raised at once.

Checked locally before any request: the key's shape, `expected_price`, `quantity`, the order id (a UUID, in `buy` and `get`) and `fields` (values must be strings, numbers or booleans; `None` values are skipped) - a bad value raises `Shop2TopupError` with `action == "FIX_INPUT"`. Bad client options (`timeout=0`, `base_url="ftp://..."`) raise `ValueError` / `TypeError`.

## Webhooks

We `POST` JSON `{"event", "timestamp", "data"}` to your URL with the headers `X-Shop2Topup-Signature: sha256=<hex HMAC-SHA256 of the raw body>` and `X-Shop2Topup-Event` (exact example in [GUIDE.md](https://github.com/shop2topup/sdk-python/blob/main/GUIDE.md) section 8). `verify_webhook` checks the signature and returns `event.type`, `event.sent_at` and `event.order` (the `Order` model; `None` for `webhook.test`).

Verify on the **raw body bytes**; never re-serialise JSON first. The receiver usually holds the webhook secret, not the API key, so `verify_webhook` needs no client.

**Setup check.** When you save the webhook URL in your panel, we first send an unsigned check: a POST with the header `X-Shop2Topup-Event: webhook.test`, the body `{"event":"webhook.test","timestamp":"…"}` and no signature header. Answer it with any 2xx within 10 seconds and do nothing else, or the panel refuses the URL. The webhook secret is created only after this check passes, and every new save makes a new secret. Every other message is signed: verify it.

**Retries.** A delivery that does not get a 2xx within 10 seconds (network error, timeout, any other status, a redirect) is sent again 30 seconds later and then 1 minute after that: 3 tries in all. Each try carries the order's current status, a fresh timestamp and a new signature. A message still waiting 1 hour after it was queued is dropped. So the same message can arrive more than once (keep your handler safe to run twice), and when your server is down for more than a few minutes the message is lost: keep the scheduled `get_many` for orders still pending.

**Save before 2xx.** Every receiver below saves the new status first (one quick write, safe to run twice), then answers 2xx within 10 seconds, then does slow work (emails, delivery to your buyer), for example in a FastAPI `BackgroundTasks` or your job queue. A 2xx ends the tries; an error answer makes us try again.

FastAPI:

```python
import os
from fastapi import FastAPI, Request, Response
from shop2topup import Shop2TopupError, verify_webhook

app = FastAPI()

@app.post("/shop2topup/webhook")
async def shop2topup_webhook(request: Request) -> Response:
    # Setup check (unsigned webhook.test when the URL is saved in the panel): 2xx, nothing else.
    if request.headers.get("X-Shop2Topup-Event") == "webhook.test" and not request.headers.get("X-Shop2Topup-Signature"):
        return Response(status_code=200)
    try:
        event = verify_webhook(await request.body(),
                               request.headers.get("X-Shop2Topup-Signature"),
                               secret=os.environ["SHOP2TOPUP_WEBHOOK_SECRET"])
    except Shop2TopupError:
        return Response(status_code=400)
    if event.order:
        mark_order(event.order.id, event.order.status)        # 1. quick save, safe to run twice
    return Response(status_code=200)                          # 2. answer; 3. slow work after (background task)
```

Flask:

```python
import os
from flask import Flask, request
from shop2topup import Shop2TopupError, verify_webhook

app = Flask(__name__)

@app.post("/shop2topup/webhook")
def shop2topup_webhook():
    # Setup check (unsigned webhook.test when the URL is saved in the panel): 2xx, nothing else.
    if request.headers.get("X-Shop2Topup-Event") == "webhook.test" and not request.headers.get("X-Shop2Topup-Signature"):
        return "", 200
    try:
        event = verify_webhook(request.get_data(),
                               request.headers.get("X-Shop2Topup-Signature"),
                               secret=os.environ["SHOP2TOPUP_WEBHOOK_SECRET"])
    except Shop2TopupError:
        return "", 400
    if event.order:
        mark_order(event.order.id, event.order.status)        # 1. quick save, safe to run twice
    return "", 200                                            # 2. answer; 3. slow work after (your queue)
```

Standard library only (`http.server`): read exactly `Content-Length` bytes from `self.rfile` and verify those; full file in [`examples/stdlib_webhook.py`](https://github.com/shop2topup/sdk-python/blob/main/examples/stdlib_webhook.py).

```python
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        # Setup check (unsigned webhook.test when the URL is saved in the panel): 2xx, nothing else.
        if self.headers.get("X-Shop2Topup-Event") == "webhook.test" and not self.headers.get("X-Shop2Topup-Signature"):
            self.send_response(200); self.end_headers(); return
        try:
            event = verify_webhook(raw, self.headers.get("X-Shop2Topup-Signature"),
                                   secret=os.environ["SHOP2TOPUP_WEBHOOK_SECRET"])
        except Shop2TopupError:
            self.send_response(400); self.end_headers(); return
        if event.order:
            mark_order(event.order.id, event.order.status)    # 1. quick save
        self.send_response(200); self.end_headers()           # 2. answer; 3. slow work after
```

- **Events.** Top-up orders: one message per unit delivered (`order.completed`) or refunded (`order.refunded`); `order.refunded` with `event.order.status == "pending"` (other units still running) is normal. Gift-card orders: one message when the order settles: `order.completed` when every code is delivered, `order.refunded` when it is refunded or partly delivered (status `partial`, the delivered codes in `event.order.codes`). Always update your order from `event.order.status` (the whole order's status), forward only (`pending` -> final), safe to run twice. A message can arrive before your `buy` call returned.
- Messages older or newer than 5 minutes are refused (`tolerance=300`). To replay a recorded message **in a test**, pass `tolerance=0` or `now=` the message's own time; never in production.
- A message can be lost (your server down for more than a few minutes): keep the scheduled `orders.get_many` for orders still `pending` in your database (see Waiting).

## Async

```python
from shop2topup import AsyncShop2Topup

async with AsyncShop2Topup() as s2t:                 # key from SHOP2TOPUP_API_KEY
    price = await s2t.catalog.price(pack_id)
    order = await s2t.orders.buy(order_id=order_id, pack_id=pack_id,
                                 expected_price=price.price, fields={"player_id": "123456789"})
    done = await s2t.orders.wait(order.id, timeout=120)
```

## Options

`Shop2Topup(api_key=None, *, base_url=None, timeout=30, max_retries=2, max_retry_wait=30, catalog_cache=300, webhook_secret=None, user_agent=None, transport=None, clock=None, sleep=None)`. `catalog_cache`: seconds that `games`, `categories`, `packs` and `find` reuse a loaded list (the API allows 2 calls a minute per list), so make one client and reuse it; 0 asks the API on every call. `catalog.price` is always live.
`api_key` falls back to `SHOP2TOPUP_API_KEY`, `base_url` to `SHOP2TOPUP_BASE_URL` (default `https://shop2topup.com/api/endpoints/v1`). Every duration is in seconds. `transport`, `clock` (epoch seconds, like `time.time`) and `sleep` are injectable for your own tests (see `shop2topup.transport`). Redirects are never followed.

## Examples

[`examples/quickstart.py`](https://github.com/shop2topup/sdk-python/blob/main/examples/quickstart.py), [`examples/fastapi_webhook.py`](https://github.com/shop2topup/sdk-python/blob/main/examples/fastapi_webhook.py), [`examples/flask_webhook.py`](https://github.com/shop2topup/sdk-python/blob/main/examples/flask_webhook.py), [`examples/stdlib_webhook.py`](https://github.com/shop2topup/sdk-python/blob/main/examples/stdlib_webhook.py).

Docs website: https://shop2topup.com/en/reseller-api/docs/sdks (all four SDKs, the guide, the FAQ, Build with AI). API reference: https://shop2topup.com/en/reseller-api/docs.

License: MIT. The Shop2Topup API itself is governed by the [Shop2Topup Terms of Service](https://shop2topup.com/en/terms-of-service).
