# Changelog

## 1.1.0 - 2026-12-17

- `catalog.games / categories / packs / find` (sync and async) load each whole list once, keep it 5 minutes (new option `catalog_cache`, seconds; 0 = off) and filter it on your side, because the API now allows 2 calls a minute per list. Threads or tasks that start together share one load; when a reload fails the old list is used for up to one hour. `pack.price` and `pack.in_stock` in a list can be up to 5 minutes old; `catalog.price`, `catalog.fields`, `players` and `orders` are unchanged and always live. `raw` of a category or game may carry `image_url` without `with_images`.
- `Category.region_note`: who can order from the category (countries, account or game edition, sign-in needs), in plain English, from the API's new `region_note`; `None` when none is written. Added as the last field, so positional construction stays as in 1.0. Match your buyer to it before picking one of a game's categories.

## 1.0.0 - 2026-12-02

First release.

- `Shop2Topup` (standard library only) and `AsyncShop2Topup` (optional `httpx`): account, catalog (games, categories, packs, price, fields, find), players.check, orders (buy, get, get_many, list, list_all, wait, wait_many), webhooks.verify.
- `orders.buy` requires `expected_price`, makes the order id once and sends the identical body on every attempt; `DUPLICATE_ORDER` returns the existing order with `already_existed=True`.
- Automatic retries for network errors, timeouts, 5xx (server `retry_after` when given) and short 429 / busy waits (`max_retries=2`, `max_retry_wait=30`); redirects never followed.
- `orders.wait_many` returns `finished`, `pending`, `not_found` and `unchecked`; `orders.list_all` sleeps through the list endpoint's 429s.
- `orders.wait` / `wait_many`: the first check comes after `first_poll_delay` (default 2 s), then every `poll_interval`.
- `err.order_may_exist`: whether the failed call may have created an order (a new `order_id` is safe only when it is False).
- Uncertainty is sticky inside one `orders.buy` call (sync and async): after an attempt with an unknown outcome (network error, timeout, unexpected answer, 5xx), a later refusal (`PRICE_INCREASED`, `OUT_OF_STOCK`, a player error, a long 429...) is checked with `orders.get`: the order found is returned with `already_existed=True`; otherwise the refusal is raised with `order_may_exist=True`. Every error from `buy` after the order id is made carries `order_id`, including an accepted order whose answer cannot be mapped and a `fields` value refused locally (the generated id).
- API answers and webhook payloads are parsed with `parse_float=Decimal`: a JSON number with a fraction (the list price) is exact, never a binary float; in `raw` such numbers are `Decimal`. A number `Decimal` cannot hold is treated like JSON that does not parse (`UNEXPECTED_RESPONSE`, keeping the order id inside `buy`; `WEBHOOK_PAYLOAD_INVALID` for a webhook).
- The configured `webhook_secret` is redacted from response text like the API key, only in what goes into an error (message, `details`, `raw`, the body snippet): a successful answer is parsed from the exact text, so an order id that happens to contain the secret comes back unchanged. The secret is held so it never shows in `repr`, `vars()` or a pickle of the client configuration.
- `wait` / `wait_many` stop (`WAIT_TIMEOUT` / the current result) when a server `Retry-After` reaches past the deadline, instead of reading once more at the deadline.
- `UNEXPECTED_RESPONSE` below HTTP 500 (an unclassified 4xx or any 3xx) is never retried, except a 429 with a `Retry-After` up to `max_retry_wait` (a proxy's rate limit: waited, then retried); any 3xx is `UNEXPECTED_RESPONSE` whatever its body.
- `expected_price` and order-id checks are full-string matches (a trailing newline is refused).
- `catalog.fields` returns `[]` for a category that needs no input (`NO_REQUIREMENTS_FOUND`, action `NONE`).
- `orders.get_many` with more than 50 ids (sync and async): the first call follows the normal retry rules; between later calls a 429 sleeps `retry_after` (whatever its length) and sends the same ids again, like `list_all`, instead of raising and dropping the orders already read (the batch endpoint allows 2 calls a minute).
- `orders.list` / `list_all` (sync and async) leave out rows without an order id (prepaid-code purchases, not orders); `total` and the page numbers stay the server's. `list_all` does not stop at a page whose rows were all left out.
- Every webhook receiver example and snippet answers the panel's unsigned setup check (`X-Shop2Topup-Event: webhook.test` without `X-Shop2Topup-Signature`) with 200 and does nothing else; everything else is verified as before. The docs describe webhook retries (3 tries, dropped after 1 h), gift-card webhooks, crash recovery with the saved order id, codes on `partial`, and refund timing.
- `GUIDE.md` and `FAQ.md` ship in the sdist and inside the installed package; standard-library `http.server` webhook example.
- Local checks with zero HTTP calls: key shape, `expected_price`, `quantity`, order-id UUIDs, `fields` values.
- Money as `Decimal`, times as aware UTC `datetime`, `raw` on every model.
- One error type `Shop2TopupError` with `action`, helpers and `ErrorCode` constants generated from the API's error catalog.
- `verify_webhook` without a client; HMAC-SHA256 on the raw body, constant-time compare, 5-minute tolerance.
