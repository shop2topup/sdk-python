# AGENTS.md - Shop2Topup Python SDK

Rules and recipes for AI coding tools writing code with `shop2topup` (Python 3.9+). Read this before writing any code that buys. The flow, every rule and the error table: [GUIDE.md](GUIDE.md); short answers: [FAQ.md](FAQ.md) (both ship with this package: in the sdist next to this file, and installed as `site-packages/shop2topup/GUIDE.md` / `FAQ.md`, next to this file's installed copy `site-packages/shop2topup/AGENTS.md`).

## Rules (follow every one)

1. **The API key lives only on the server**, read from the environment: `Shop2Topup()` reads `SHOP2TOPUP_API_KEY` (and `SHOP2TOPUP_BASE_URL`). Never hard-code it, never send it to a browser or mobile app, never log it, never commit it. Without `SHOP2TOPUP_BASE_URL` the SDK talks to **production**: real orders, real money.
2. **Money is never a float.** Every amount is `decimal.Decimal` (`price.price`, `pack.price`, `order.charged`, `account.balance`, `err.current_price`). Store it as a decimal/numeric column or as text. Do not call `float()` on it.
3. **Store `order_id` before `buy`, and reuse it.** Make it with `shop2topup.new_order_id()` (or `str(uuid.uuid4())`), save it with your own order row, then call `orders.buy(order_id=...)`. After an unclear failure, call `buy` again with the **same** id: you get the existing order (`order.already_existed is True`) and no second charge. After a crash or a restart, resume with the saved order id: read it first (`orders.get(saved_id)`). Found: that is your order. `ORDER_NOT_FOUND`: call `buy` again with the same saved id.
4. **A new `order_id` only when `err.order_may_exist` is `False`.** Retrying with the same `order_id` is always safe. `order_may_exist` is `True` for a network error, `TIMEOUT`, `UNEXPECTED_RESPONSE`, any 5xx, `DUPLICATE_ORDER` and action `CHECK_ORDER`: keep the id and call `buy` again later (or `orders.get(order_id)`). It is `False` when the server refused with a 4xx (`INSUFFICIENT_BALANCE`, `PLAYER_NOT_FOUND`, `OUT_OF_STOCK`, ...) or the SDK refused before sending: this call made no order. `order_may_exist` speaks only for the call that raised it. Never switch to a new id for a purchase just because a resumed call was refused (`PRICE_INCREASED`, `OUT_OF_STOCK`...): such a refusal does not prove the earlier attempt made no order. A buyer buying the same pack again is a new purchase with a new id.
5. **`expected_price` = `catalog.price(pack_id).price`, the exact value you showed.** It is required. Call `catalog.price` when you show the pack at checkout, keep that `Decimal` with the cart line, send it unchanged. `pack.price` from the list is a browsing guide, not the value to send. Never fetch a fresh price just to fill `expected_price`. On `PRICE_INCREASED`, show `err.current_price` to the buyer and ask again (`None` when the account cannot see prices, e.g. prices locked).
6. **Build the form from `catalog.fields(category_id)`**, not hard-coded per game. Send the answers as `fields={"player_id": ..., "zone_id": ...}`: values are strings, numbers or booleans (sent as strings); a list or dict value is refused locally with `INVALID_PARAMETER_FORMAT` (`err.details["field"]`). A category that needs no input (every gift card) returns `[]`.
7. **Gift cards (`pack.type == "voucher"`): skip `players.check` and send `fields={}`** (unless `catalog.fields` lists something). **Codes:** when an order is `completed`, all its codes are in `order.codes`. On `partial`, gift cards from stock have their delivered codes in `order.codes`; packs delivered per unit (top-ups, and some gift-card packs) have them in each unit's `codes`. Collect from both; do not decide from the pack type.
8. **Top-ups: show `players.check(...).player_name` to the buyer before payment.** `needed is False` means the pack needs no player: go to `buy`. `PLAYER_CHECK_UNAVAILABLE` does NOT mean the id is wrong. `buy` checks the player itself. `players.check` never creates an order: ignore `order_may_exist` on its errors. Its daily quota is per account and pack.
9. **Waiting pattern.** After `buy`, `orders.wait(order.id, timeout=120)` while the buyer is on the page (first check after 2 s, then every 20 s). `wait` makes its last read when the timeout comes, so it can end up to that one read's duration after `timeout`. On `WAIT_TIMEOUT` show "processing" and keep the order `pending` in your database: a **webhook** (top-ups and gift cards) updates it, and a **scheduled job** (every few minutes) calls `orders.get_many` for orders still `pending` (catches webhooks lost while your server was down; `get_many` takes any number of ids and sleeps through the batch limit between its calls). Never poll faster than the SDK (3 checks a minute per order, 2 batch or list calls a minute); do not loop on `orders.get`, and do not wrap SDK calls in your own retry loop.
10. **A failed top-up stays `pending` until refunded.** A top-up that fails at the supplier stays `pending` until it is refunded automatically; this can take from under an hour to several hours. There is no "failed" status: money is either delivered or back in your wallet. `pending` is not failure, `WAIT_TIMEOUT` is not failure: the order still exists.
11. **Verify webhooks on the raw body bytes** with `verify_webhook(raw_bytes, signature_header, secret=...)`. FastAPI: `await request.body()`; Flask: `request.get_data()`; Django: `request.body`; `http.server`: `self.rfile.read(content_length)`. Never `json.loads` then re-dump before verifying. **Setup check:** when the webhook URL is saved in the panel, we first send an unsigned check (header `X-Shop2Topup-Event: webhook.test`, body `{"event":"webhook.test","timestamp":"..."}`, no signature header): answer it with any 2xx within 10 s and do nothing else, or the panel refuses the URL (the secret is created only after this check passes; every new save makes a new secret). Every other message is signed: verify it. **Save before 2xx:** save the new status first (one quick write, safe to run twice), then answer 2xx within 10 s, then do slow work (emails, delivery), e.g. a FastAPI `BackgroundTasks` or your job queue. A 2xx ends the tries; an error answer makes us try again. **Retries:** a delivery without a 2xx within 10 s is sent again 30 s later and then 1 minute after that (3 tries in all, each with the order's current status, a fresh timestamp and a new signature); a message still waiting 1 hour after it was queued is dropped. So the same message can arrive more than once, and a message can be lost: keep the scheduled `orders.get_many`. **Events:** top-up orders send one message per unit delivered (`order.completed`) or refunded (`order.refunded`); gift-card orders send one message when the order settles (`order.completed` when every code is delivered, `order.refunded` when it is refunded or partly delivered: status `partial`, the delivered codes in `event.order.codes`). Always update from `event.order.status` (the whole order's status), forward only (`pending` -> final). A message can arrive before `buy` returned.
12. **`tolerance=0` / `now=` only to replay recorded messages in tests.** Production keeps the default 5 minutes.
13. Branch on `err.action` (or `err.code`), never on `err.message`. `NONE` means nothing to do; a newer action string is passed through unchanged. `SIGN_IN` is not sent by the API today: a wrong or revoked key is `INVALID_API_KEY` (HTTP 401, action `FIX_INPUT`).
14. Every duration is in **seconds** (`timeout`, `first_poll_delay`, `poll_interval`, `max_retry_wait`, `tolerance`, `err.retry_after`).

## Methods

```python
from shop2topup import Shop2Topup, AsyncShop2Topup, Shop2TopupError, ErrorCode, new_order_id, verify_webhook

s2t = Shop2Topup(api_key=None, *, base_url=None, timeout=30, max_retries=2, max_retry_wait=30, catalog_cache=300,
                 webhook_secret=None, user_agent=None, transport=None, clock=None, sleep=None)

s2t.account.get() -> Account                                  # .email, .balance (Decimal)

s2t.catalog.games(*, locale=None, with_images=False) -> list[Game]            # .id .name .description .image_url
s2t.catalog.categories(*, game_id=None, locale=None, with_images=False) -> list[Category]  # .game_id .game_name .region_note (who can order: match the player before picking); locale has no effect today
s2t.catalog.packs(*, category_id=None, locale=None, with_images=False) -> list[Pack]
    # with_images and locale have no effect on packs today: .image_url None, descriptions not translated
    # Pack: .id .name .category_id .type ('topup'|'voucher') .in_stock .price (Decimal|None, a guide) .prices_locked
s2t.catalog.price(pack_id) -> PackPrice                       # .price (Decimal, exact: send it as expected_price) .list_price .discount .in_stock .at
s2t.catalog.fields(category_id) -> list[Field]                # [] for gift cards; .name .type ('text'|'number'|'single_select'|'multi_select') .placeholder .options
s2t.catalog.find(text, *, type=None) -> list[Pack]            # name/category/game contains text, case+accent-insensitive
# games, categories, packs, find: lists kept 5 min (catalog_cache, seconds), so call them freely with ONE client per process; price is always live

s2t.players.check(*, pack_id, player_id, fields=None) -> PlayerCheck   # top-ups: .needed .player_id .player_name .region .zone_id

s2t.orders.buy(*, pack_id, expected_price, fields=None, quantity=1, order_id=None) -> Order
s2t.orders.get(order_id) -> Order
s2t.orders.get_many(order_ids) -> OrderBatch                  # .orders .not_found (50 per HTTP call, split for you; a 429 between calls is slept through)
s2t.orders.list(*, status=None, from_=None, to=None, page=None, limit=None) -> OrderPage  # .orders .page .limit .total .total_pages
    # rows without an order id (prepaid-code purchases) are left out; .total and the page numbers are the server's
s2t.orders.list_all(*, status=None, from_=None, to=None, limit=100) -> Iterator[Order]
s2t.orders.wait(order_id, *, timeout=600, first_poll_delay=2, poll_interval=20, on_update=None) -> Order   # raises WAIT_TIMEOUT (err.order); may end one read after timeout
s2t.orders.wait_many(order_ids, *, timeout=600, first_poll_delay=2, poll_interval=30, on_update=None) -> WaitManyResult
    # .finished .pending (last-seen, unfinished) .not_found .unchecked (ids never read before the timeout)

s2t.webhooks.verify(raw_body, signature_header, *, secret=None, tolerance=300, now=None) -> WebhookEvent
verify_webhook(raw_body, signature_header, *, secret, tolerance=300, now=None) -> WebhookEvent
    # WebhookEvent: .type ('order.completed'|'order.refunded'|'webhook.test'|...) .sent_at .order .message .raw
new_order_id() -> str                                          # UUID v4; also Shop2Topup.new_order_id()
```

`Order`: `.id .status ('pending'|'completed'|'refunded'|'partial') .is_finished .quantity .charged (Decimal) .currency .player_id .player_name .pack_name .created_at .finished_at .codes (list[Code]: .code .serial .expires_at) .units (list[Unit]: .n .status .amount .codes ...) .summary (.total .completed .pending .refunded) .already_existed .raw`. Gift cards from stock have no units (`units` empty, `summary` None); packs delivered per unit (top-ups, some gift-card packs) have units. `charged` stays the amount charged at creation, also after a refund. Refunded on `partial`: for orders with units, the sum of `amount` of the units with status `refunded`; gift-card orders without units: the codes not delivered (`quantity` minus delivered codes) were refunded to your wallet, no itemised amount. Times are aware UTC `datetime`. Every model has `.raw` (the server's object).

`AsyncShop2Topup` has the same methods as `async def` (`list_all` is an async iterator); it needs `pip install "shop2topup[async]"` unless you pass `transport=`.

`Shop2TopupError`: `.code .message .action .retryable .retry_after .status .details .order_id .order .order_may_exist .raw`; helpers `.is_(code)`, `.is_insufficient_balance()`, `.is_player_not_found()`, `.is_out_of_stock()`, `.is_price_increased()`, `.is_rate_limited()`, properties `.current_price`, `.expected_price`, `.available_quantity`. `OUT_OF_STOCK`: not enough stock for this quantity right now (there may be fewer): try fewer, later, or another pack. `INSUFFICIENT_STOCK` (some packs only): fewer left than asked, `err.available_quantity` says how many. `.status` is the HTTP status, 0 when no answer came back (network) or the SDK refused before sending.

| `err.action` | Do |
|---|---|
| `FIX_INPUT` | fix the request (field in `err.details["field"]`, quantity, player id); `INVALID_API_KEY` / `MISSING_API_KEY` (401): the key is wrong or was replaced |
| `TOP_UP` | reload the wallet |
| `CHOOSE_OTHER` | offer another pack (`err.details["player_region"]`) |
| `RETRY_SOON` / `RETRY_LATER` | try again after `err.retry_after` seconds (the SDK already retried short waits) |
| `CHECK_ORDER` | the order may exist: `orders.get(order_id)`, or `buy` again with the same `order_id` |
| `CONTACT_SUPPORT` | stop; a person must act (`SIGN_IN` is not sent by the API today) |
| `NONE` | nothing to do (`NO_REQUIREMENTS_FOUND`, which `catalog.fields` already turns into `[]`) |

## Webhook messages

```
POST /your/webhook/path
Content-Type: application/json
X-Shop2Topup-Signature: sha256=<64 hex chars: HMAC-SHA256 of the raw body with your webhook secret>
X-Shop2Topup-Event: order.completed
User-Agent: shop2topup-webhook/1.0

{"event":"order.completed","timestamp":"2026-12-02T10:00:00.000Z","data":{"order_id":"0b6f3c2e-...","status":"completed","player_id":"123456789","player_name":"PlayerOne","subcategory_name":"FF 100 Diamonds","quantity":1,"charged_amount":"0.950000","currency":"USD","created_at":"...","completed_at":"...","sub_transaction_summary":{"total":1,"completed":1,"pending":0,"refunded":0,"failed":0,"retrying":0,"processing":0}}}
```

The summary's `failed`, `retrying` and `processing` counts are old fields (always 0); `event.order.summary` keeps `total`, `completed`, `pending`, `refunded`, and `raw` keeps everything. Gift-card orders carry no summary; their delivered codes are in `data.vouchers` (`event.order.codes`).

The setup check sent when the URL is saved in the panel has no signature header and no `data`:

```
POST /your/webhook/path
Content-Type: application/json
X-Shop2Topup-Event: webhook.test

{"event":"webhook.test","timestamp":"2026-12-02T10:00:00.000Z"}
```

Header names are case-insensitive. `verify_webhook` maps `data` to `event.order` (the same `Order` model as `orders.get`, without units): use `event.order.id` and `event.order.status`, not `data["order_id"]` by hand.

## Recipes

### FastAPI webhook receiver

```python
import os
from fastapi import FastAPI, Request, Response
from shop2topup import Shop2TopupError, verify_webhook

app = FastAPI()

@app.post("/shop2topup/webhook")
async def webhook(request: Request) -> Response:
    # Setup check (unsigned webhook.test when the URL is saved in the panel): 2xx, nothing else.
    if request.headers.get("X-Shop2Topup-Event") == "webhook.test" and not request.headers.get("X-Shop2Topup-Signature"):
        return Response(status_code=200)
    raw = await request.body()                       # raw bytes, before any JSON parsing
    try:
        event = verify_webhook(raw, request.headers.get("X-Shop2Topup-Signature"),
                               secret=os.environ["SHOP2TOPUP_WEBHOOK_SECRET"])
    except Shop2TopupError:
        return Response(status_code=400)
    if event.order:                                  # None for 'webhook.test'
        update_shop_order(event.order.id, event.order.status)   # 1. quick save, idempotent: only move forward
    return Response(status_code=200)                 # 2. answer within 10 s (an error answer is tried again); 3. slow work after
```

### Flask webhook receiver

```python
import os
from flask import Flask, request
from shop2topup import Shop2TopupError, verify_webhook

app = Flask(__name__)

@app.post("/shop2topup/webhook")
def webhook():
    # Setup check (unsigned webhook.test when the URL is saved in the panel): 2xx, nothing else.
    if request.headers.get("X-Shop2Topup-Event") == "webhook.test" and not request.headers.get("X-Shop2Topup-Signature"):
        return "", 200
    try:
        event = verify_webhook(request.get_data(), request.headers.get("X-Shop2Topup-Signature"),
                               secret=os.environ["SHOP2TOPUP_WEBHOOK_SECRET"])
    except Shop2TopupError:
        return "", 400
    if event.order:
        update_shop_order(event.order.id, event.order.status)   # 1. quick save
    return "", 200                                              # 2. answer; 3. slow work after (your queue)
```

### Standard library (`http.server`, no framework)

```python
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from shop2topup import Shop2TopupError, verify_webhook

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))   # the exact signed bytes
        # Setup check (unsigned webhook.test when the URL is saved in the panel): 2xx, nothing else.
        if self.headers.get("X-Shop2Topup-Event") == "webhook.test" and not self.headers.get("X-Shop2Topup-Signature"):
            self.send_response(200); self.end_headers(); return
        try:
            event = verify_webhook(raw, self.headers.get("X-Shop2Topup-Signature"),
                                   secret=os.environ["SHOP2TOPUP_WEBHOOK_SECRET"])
        except Shop2TopupError:
            self.send_response(400); self.end_headers(); return
        if event.order:
            update_shop_order(event.order.id, event.order.status)   # 1. quick save
        self.send_response(200); self.end_headers()                 # 2. answer; 3. slow work after

ThreadingHTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
```

Full file with a body-size limit: [examples/stdlib_webhook.py](examples/stdlib_webhook.py).

### Django view

```python
import os
from django.http import HttpResponse, HttpResponseBadRequest
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from shop2topup import Shop2TopupError, verify_webhook

@csrf_exempt
@require_POST
def shop2topup_webhook(request):
    # Setup check (unsigned webhook.test when the URL is saved in the panel): 2xx, nothing else.
    if request.headers.get("X-Shop2Topup-Event") == "webhook.test" and not request.headers.get("X-Shop2Topup-Signature"):
        return HttpResponse(status=200)
    try:
        event = verify_webhook(request.body, request.headers.get("X-Shop2Topup-Signature"),
                               secret=os.environ["SHOP2TOPUP_WEBHOOK_SECRET"])
    except Shop2TopupError:
        return HttpResponseBadRequest()
    if event.order:
        update_shop_order(event.order.id, event.order.status)   # 1. quick save
    return HttpResponse(status=200)                              # 2. answer; 3. slow work after (your queue)
```

### Testing a handler with a recorded (old) message

```python
# Test code only: a recorded message is older than 5 minutes, so turn the age check off or pin `now`.
event = verify_webhook(recorded_body, recorded_signature, secret=secret, tolerance=0)
same = verify_webhook(recorded_body, recorded_signature, secret=secret, now=recorded_timestamp)
```

### Checkout: buy, then wait briefly

```python
from shop2topup import Shop2Topup, Shop2TopupError, new_order_id

s2t = Shop2Topup()                                   # SHOP2TOPUP_API_KEY from the environment

def fulfil(shop_order):
    order = None
    # 1. the id is saved BEFORE buying; a re-run of this job reuses it
    if not shop_order.s2t_order_id:
        shop_order.s2t_order_id = new_order_id()
        shop_order.save()
    else:
        # A resumed run (crash, restart, job retry): read the saved id first. Found: that is the order.
        try:
            order = s2t.orders.get(shop_order.s2t_order_id)
        except Shop2TopupError as err:
            if err.code != "ORDER_NOT_FOUND":
                raise                                # ORDER_NOT_FOUND: buy below with the SAME id
    try:
        if order is None:
            order = s2t.orders.buy(order_id=shop_order.s2t_order_id,   # never a new id for this purchase
                                   pack_id=shop_order.pack_id,
                                   quantity=shop_order.quantity,
                                   expected_price=shop_order.shown_unit_price,   # catalog.price(...).price shown to the buyer
                                   fields=shop_order.fields)                     # {} for gift cards
    except Shop2TopupError as err:
        if err.order_may_exist or err.retryable:
            raise                                    # let the job runner retry with the SAME id
        # A refusal of THIS call (order_may_exist False). Keep s2t_order_id: a refusal on a resumed id does not
        # prove an earlier attempt made no order, so never buy this purchase again under a new id.
        shop_order.refuse(code=err.code, action=err.action)
        return
    try:
        done = s2t.orders.wait(order.id, timeout=120)
    except Shop2TopupError as err:
        if err.code == "WAIT_TIMEOUT":               # still pending: the webhook and the cron below finish it
            shop_order.mark_processing()
            return
        raise
    apply_status(shop_order, done)
```

### Shop2Topup status -> your shop's state

```python
from decimal import Decimal

def delivered_codes(order):
    # completed: every code is in order.codes. partial: packs delivered per unit have theirs in each unit's codes.
    codes = [c.code for c in order.codes] + [c.code for u in order.units for c in u.codes]
    return list(dict.fromkeys(codes))                # collect from both, without repeats

def apply_status(shop_order, order):
    if order.status == "pending":
        shop_order.mark_processing()                 # a failed top-up stays pending until its automatic refund
    elif order.status == "completed":
        shop_order.complete(codes=delivered_codes(order))
    elif order.status == "partial":
        codes = delivered_codes(order)
        if order.units:                              # refunded = sum of amount of the units with status "refunded"
            refunded = sum((u.amount or Decimal(0) for u in order.units if u.status == "refunded"), Decimal(0))
            shop_order.complete_partly(codes=codes, refunded_amount=refunded)
        else:                                        # gift cards without units: the codes not delivered were refunded
            shop_order.complete_partly(codes=codes, refunded_count=order.quantity - len(codes))
    elif order.status == "refunded":
        shop_order.cancel_and_refund_buyer()
```

### Scheduled job: finish what is still pending (every few minutes)

```python
pending_ids = [o.s2t_order_id for o in ShopOrder.pending()]
batch = s2t.orders.get_many(pending_ids)             # 50 per call; sleeps through the 2-calls-a-minute limit
for order in batch.orders:
    if order.is_finished:
        apply_status(ShopOrder.by_s2t_id(order.id), order)
```

More: [GUIDE.md](GUIDE.md), [FAQ.md](FAQ.md), [README.md](README.md), [llms.txt](llms.txt), [examples/](examples/).
