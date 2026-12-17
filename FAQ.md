# Shop2Topup SDK — FAQ

Short answers for developers and AI coding tools. The flow and the rules are in [GUIDE.md](GUIDE.md).

## Money and orders

**The network died during `buy`. Was I charged?**
Maybe — so don't guess. Read the order: `orders.get(orderId)` with the **same** `orderId`. Found: that is your order, charged once. `ORDER_NOT_FOUND`: call `buy` again with the same id. (`buy` again with the same id never charges twice either: if the first call went through you get that order back, `order.alreadyExisted` = true. The SDK already does this itself for short network errors inside one `buy` call.)

**Can I make a new `orderId` when a purchase fails?**
Only when you know no order exists for the old one. `err.orderMayExist` speaks only for the call that raised it: `false` means that call made no order (a 4xx like `INSUFFICIENT_BALANCE`, `PLAYER_NOT_FOUND`, `OUT_OF_STOCK`, or the SDK refused before sending); `true` (network error, `TIMEOUT`, a 5xx, `CHECK_ORDER`) means it may have — keep the id. If that id was already sent before (an earlier run, before a crash), a refusal now proves nothing about the earlier attempt: `orders.get(orderId)` decides.

**What should I save before calling `buy`?**
The `orderId`, and with it everything you send: pack, quantity, fields, and the confirmed `expectedPrice`. On a retry send exactly the same. Keep that row until the order is final.

**After a crash, how do I find the purchase to resume?**
By your own shop's order (or cart/checkout) id: store our `orderId` on that row before calling `buy`. On restart, read every row that has an `orderId` and no final status first (`orders.get`, or `orders.getMany` for many). Only the ones that answer `ORDER_NOT_FOUND` get `buy` again, with the same `orderId`.

**I resume a purchase saved yesterday. Is the stored `expectedPrice` still used?**
Yes — it is a ceiling. If our price is now higher, the order is refused with `PRICE_INCREASED` and nothing is charged; if it is lower or equal, you are charged the current (lower or equal) price. The server checks the price before it checks the id, so read the order first (previous answer): a `PRICE_INCREASED` on a resumed id does not mean the first attempt failed.

**`CHECK_ORDER` — should I call `get` or `buy` again?**
`orders.get(orderId)` first. Found: done. `ORDER_NOT_FOUND`: `buy` again with the same `orderId`.

**The same buyer buys the same pack again.**
That's a new purchase: a new order in your shop, a new `orderId`. Reuse an id only to retry the *same* purchase.

**Where do I get `expectedPrice`?**
From `catalog.price(packId).price`, at the moment you show the price to your buyer — send that same string. (The list price `pack.price` is a browsing guide; it can be rounded.) If our price went up in between you get `PRICE_INCREASED` and nothing is charged.

**After a refund, `order.charged` still shows the amount.**
`charged` is what was charged at creation. `refunded` means all of it is back in your wallet; for `partial` with units, add up `unit.amount` of the units with status `refunded`; a gift-card order without units shows no itemised amount: the codes not delivered were refunded. `order.finishedAt` can be `null` on a refunded order.

**Why is `price` a string?**
Floats lose cents (`0.1 + 0.2 ≠ 0.3`). Amounts are six-decimal USD strings; keep them as strings or decimals. Python gives you `Decimal`.

**Why is `pack.price` null?**
Your account's prices are hidden (never reloaded and older than 7 days): `pack.pricesLocked` is true and `catalog.price` answers `RELOAD_REQUIRED`. Reload your wallet once.

**My order is `pending` for a long time. Is it stuck?**
Most top-ups finish in seconds to a few minutes. When the supplier fails, the order stays `pending` until it is refunded automatically, which can take from under an hour to several hours. It never ends in "failed": the money is either delivered or back in your wallet.

**What does `partial` mean? Where did the money go?**
Some of it was delivered and the rest refunded to your wallet. For orders with units, `order.summary` gives the counts and `order.units` lists each unit's status. Deliver what arrived to your buyer and refund them for the rest.

**Are refunds automatic?**
Yes, to your Shop2Topup wallet. You don't call anything.

**Where are the gift-card codes?**
Once the order is `completed`: all in `order.codes` (`code`, and `serial` / `expiresAt` when the card has them). On `partial`: gift cards from stock have their delivered codes in `order.codes`; packs delivered per unit (some gift-card packs, top-ups that return a code) have them in each unit (`order.units[i].codes`). Collect from both; don't decide from `pack.type`. Treat codes like cash: anyone holding one can use it.

**Can I buy several of one pack in one order?**
Yes, `quantity`. Top-ups (and per-unit packs) deliver each unit on its own, which is how an order can end `partial`.

**`OUT_OF_STOCK` or `INSUFFICIENT_STOCK`?**
`OUT_OF_STOCK`: not enough stock for this quantity right now — there may be fewer left; try fewer, later, or another pack. `INSUFFICIENT_STOCK` (some packs only): fewer than you asked, and `err.availableQuantity` says how many — order that many.

**What does `pack.inStock` promise?**
In a list it can be up to 5 minutes old (the SDK keeps lists that long); `catalog.price` gives the live one. It's a guide for your shop, not a reservation: the order is checked again when you place it.

**Which ids should I store?**
Your `orderId` (UUID) with your own order. `pack.id`, `category.id`, `game.id` for your catalogue mapping. You never need our internal ids.

## Players and fields

**How do I know which fields to ask for?**
`catalog.fields(categoryId)`. Build the form from it (text, number, select with `options`). Don't hard-code per game: fields can change.

**Do I have to call `players.check` before `buy`?**
No — `buy` checks the player itself. `players.check` is for showing the player name to your buyer before they pay, which avoids top-ups to a mistyped id.

**Does `players.check` fail the same way as `buy`?**
Yes: the same error type, codes and `action` (`PLAYER_NOT_FOUND`, `REGION_MISMATCH`, `PLAYER_CHECK_UNAVAILABLE`…). It never creates an order, so ignore `orderMayExist` there (it can read `true` on a 503 or a network error; it only matters for `buy`).

**`PLAYER_NOT_FOUND` vs `PLAYER_CHECK_UNAVAILABLE`?**
`PLAYER_NOT_FOUND`: the game confirmed the id does not exist — ask the buyer to fix it. `PLAYER_CHECK_UNAVAILABLE`: we couldn't check right now; the id was **not** rejected — try again in a few minutes.

**`REGION_MISMATCH` — what do I tell the buyer?**
Their account is in a region this pack can't serve. `err.details` carries their region; offer the pack of that region.

**`players.check` answered `needed = false`.**
This pack needs no player (most gift cards). Go straight to `buy`.

**Gift cards: what do I pass for the player and the fields?**
Nothing. Skip `players.check` for packs with `type` `voucher`; `catalog.fields` returns an empty list for their category; send `fields: {}`.

**My script only takes a player id. How do I fill `fields` without hard-coding?**
Read `catalog.fields(categoryId)`. If the only field is `player_id`, put the id there; if there are more (`zone_id`, `server`…), ask for each one — select fields list their allowed `options`.

**How do I send a select field?**
Every field value is text. For `single_select` send one of the field's `options` exactly. `multi_select` has no several-values format on the API today: send one option.

**What does action `NONE` mean?**
Nothing to do for that request. The server uses it for "this category needs no input", which `catalog.fields` already turns into an empty list.

**I hit a 429 on `players.check`.**
Player checks have a daily quota per account and pack; the error carries the quota and when it resets at midnight UTC (`err.retryAfter`, `err.details.reset_at`). Check a player once and remember the answer for the checkout.

## Speed and limits

**How often may I check an order?**
3 times a minute per order (`orders.get`), 2 times a minute for `getMany` / `list`. `orders.wait` and `orders.waitMany` already respect this. Never loop on `get` yourself.

**I have hundreds of pending orders.**
`orders.waitMany(ids)` or a scheduled `orders.getMany(ids)` (50 per call; past 100 ids it waits for the API's limit between calls, so 300 ids take about 2 minutes). Better: webhooks first, `getMany` as the back-up.

**Should I cache the catalogue?**
The SDK does it for you since 1.1.0: each list is loaded once and kept 5 minutes (`catalogCache`), as long as you reuse one client. Prices change; take the exact one with `catalog.price` when the buyer is about to pay.

**Do packs have images or translated descriptions?**
Not yet: the server ignores `withImages` and `locale` for packs, and `locale` for categories (pack images come back empty). Only games (`catalog.games`) use `locale` today.

**Does the SDK retry by itself?**
Up to 2 more tries (`maxRetries`) for network errors, timeouts, and answers the server marks retryable: it waits the server's `retryAfter` when there is one, else a short back-off. A wait longer than `maxRetryWait` (30 s) is never slept through: the error comes to you at once with `retryAfter` (for example `PLAYER_CHECK_UNAVAILABLE`, 60 s). So a 429, a "busy" or `PRICING_UPDATING` (409, 30 s) is retried; `OUT_OF_STOCK` and any other refusal come straight to you.

## Webhooks

**Webhook or polling?**
Both: webhook for speed, a scheduled `getMany` for orders still `pending` in your database (a message is tried 3 times over about 2 minutes, then lost if your server was down).

**Which orders send webhooks?**
Every order placed with your API key. Top-up orders (and packs delivered per unit): one message per delivered or refunded unit. Gift-card orders from stock: one message when the order settles (`order.completed`, or `order.refunded` for refunded and `partial`), with the delivered codes.

**The panel refuses my webhook URL.**
When you save the URL we first send an unsigned check (header `X-Shop2Topup-Event: webhook.test`, no signature header). Your endpoint must answer it 2xx within 10 seconds, without verifying and without doing anything. The secret is created only after that. Every other message is signed: verify those.

**Is a webhook sent again if my server fails?**
Yes: no 2xx within 10 seconds (or an error answer) and it is sent again 30 seconds later, then 1 minute after that — 3 tries, each with the order's current status, a fresh timestamp and a new signature. A message still waiting 1 hour after it was queued is dropped.

**The signature check fails.**
You must verify the **raw** body bytes as received. Frameworks that parse JSON first (Express `express.json()`, Laravel `$request->all()`) change the bytes: use `express.raw`, `$request->getContent()`, `await request.body()` (FastAPI), `request.get_data()` (Flask), `io.ReadAll(r.Body)` (Go).

**`WEBHOOK_TIMESTAMP_TOO_OLD`.**
The message is older than 5 minutes, or your server clock is wrong. Fix the clock (NTP). You can widen `tolerance`, but don't turn it off in production.

**How do I test my handler with a recorded (old) webhook?**
Verify with `tolerance: 0` (turns the age check off; in Go, `Tolerance: shop2topup.NoTimestampCheck`, because 0 means the default there) or with `now` set to the message's own time. Test code only — keep the default 5 minutes in production.

**A webhook arrived for an order I don't have yet.**
It can arrive before your `buy` call returns. If you save the `orderId` before calling `buy` (you should), you'll find it. If you really don't have it, create a row from the verified event (`event.order.id` + status) so nothing is lost, then answer 200.

**Webhook vs. polling — which wins?**
Both update the same row through the same rule: only move forward (`pending` → final). Then the order they arrive in doesn't matter.

**I got the same order twice.**
Normal: one message per unit, a message is sent again when your answer was late or not 2xx, and `event.order.status` is the whole order's status at that moment. Make the handler safe to run twice (update your order only when the status moves forward).

**How do I test my webhook endpoint?**
Panel → API Access → send a test webhook. It arrives signed, as `event.type = 'webhook.test'` with `event.order = null` and a `message`. (Different from the unsigned setup check sent when you save the URL.)

## Keys and security

**Where do I keep the key?**
On your server only: an environment variable or a secret store. Never in browser JavaScript, a mobile app, a public repo, or logs.

**Can I call the API from a browser or mobile app?**
No. Your app talks to your server; your server talks to Shop2Topup.

**I think my key leaked.**
Panel → API Access → generate a new key (needs 2FA). The old one stops working at once. Then update your server.

**`IP_NOT_ALLOWED`.**
The call came from an address not in your key's allowlist. Add your server's outgoing IP (not your laptop's) in the panel.

**Several shops on one account?**
One key per account. Several shops can share it from the same server; keep their `orderId`s in one place so ids never collide.

**Time zones?**
All times are UTC (ISO 8601).

## Testing

**How do I test without spending money?**
There is no test mode yet. Test with the cheapest pack you sell and a small wallet balance. Unit-test your own code with the SDK's injectable HTTP client.

**My language isn't listed.**
Use the HTTP API directly: the API reference is at https://shop2topup.com/en/reseller-api/docs and the OpenAPI file at https://shop2topup.com/openapi.json. Keep the rules of this guide in your own client: one order id per purchase, reused on every retry; the expected price you showed; waiting within the limits; webhook checks on the raw body.
