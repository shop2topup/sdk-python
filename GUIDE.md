# Shop2Topup integration guide

Sell game top-ups and gift cards from your own shop, app or bot, paid from your Shop2Topup wallet. This guide is the same for every SDK (Node.js, Python, Go, PHP). Each SDK's `README.md` has its install line; AI coding tools read the SDK's `AGENTS.md` first.

Questions not answered here: [FAQ.md](FAQ.md).

---

## 1. What you sell

| Kind | `pack.type` | What your buyer gets | What you send |
|---|---|---|---|
| **Top-up** | `topup` | the game credits land in their player account | the player's id (and zone/server for some games) |
| **Gift card** | `voucher` | a code (and sometimes a serial and an expiry date) | nothing about the player |

Both are bought the same way. Only the result differs: a top-up order finishes `completed` with nothing to hand over; a gift-card order finishes `completed` with its codes in `order.codes` (on `partial`, see "Codes" in §5).

The catalogue has three levels:

| SDK word | Example | API name |
|---|---|---|
| **game** | Free Fire, PUBG Mobile, Valorant | big category |
| **category** | "Free Fire Diamonds (Global)", "Valorant EU gift cards" | category |
| **pack** | "FF 100 Diamonds" — the thing you buy | subcategory (`item_id`) |

`fields` are the inputs a category needs from your buyer (`player_id`, `zone_id`, `server`…).

A category's **region note** (Node and PHP `regionNote`, Python `region_note`, Go `RegionNote`; API `region_note`) says who can order from it, in plain English: which countries' players, which account or game edition, any sign-in need. For example "Players from Thailand only." or "Every account except China mainland server accounts." When a game has several categories (one per region), match your buyer to the note before you pick a category; an order for a player the category does not serve is refused, or fails and is refunded. It is empty when none is written.

---

## 2. Before you write code

1. **API key** — reseller panel → *API Access* → generate (needs your 2FA code). The full key `keyId.secret` is shown **once**; store it in your server's secrets (env `SHOP2TOPUP_API_KEY`). One key per account: generating a new one switches the old one off at once (at most 10 generations a day).
2. **IP allowlist** (recommended) — same page. Add your server's outgoing IP; calls from any other address get `IP_NOT_ALLOWED`.
3. **Webhook** (recommended) — same page: your HTTPS URL. Deploy your receiver first: when you save the URL, we send it an **unsigned setup check** (header `X-Shop2Topup-Event: webhook.test`, no signature header) and the URL is accepted only if it answers 2xx within 10 seconds (§8). Then the panel shows a **webhook secret** once (store it as `SHOP2TOPUP_WEBHOOK_SECRET`). Every save makes a new secret.
4. **Wallet** — orders are paid from your wallet balance. A never-reloaded account sees prices only during its first 7 days.

The key spends your money. Use it only on your server — never in a browser, a mobile app or a public repository.

Every SDK reads `SHOP2TOPUP_API_KEY` (and `SHOP2TOPUP_BASE_URL`, if set) from the environment when you don't pass them. Without `SHOP2TOPUP_BASE_URL` the SDK talks to **production** (`https://shop2topup.com/api/endpoints/v1`): real orders, real money.

---

## 3. The whole flow

```
games → categories → packs → fields      (once, then cache it)
price(pack)                              (show this price to your buyer)
players.check(pack, player)              (top-ups only: show the player name, buyer confirms)
orders.buy(pack, expectedPrice = the price you showed, fields)
orders.wait(orderId)  or  webhook        (completed / refunded / partial)
```

Gift cards (`pack.type === 'voucher'`) need no player: skip `players.check`, and send `fields: {}` unless `catalog.fields` lists something.

### Node.js / TypeScript

```ts
import { Shop2Topup, newOrderId } from '@shop2topup/sdk';

const s2t = new Shop2Topup({ apiKey: process.env.SHOP2TOPUP_API_KEY! });

const games      = await s2t.catalog.games();
const categories = await s2t.catalog.categories({ gameId: games[0].id });
const packs      = await s2t.catalog.packs({ categoryId: categories[0].id });
const fields     = await s2t.catalog.fields(categories[0].id);      // build your form from this

const price  = await s2t.catalog.price(packs[0].id);                // show price.price to the buyer
const player = await s2t.players.check({ packId: packs[0].id, playerId: '123456789' });
// show player.playerName, buyer confirms

const orderId = newOrderId();                                       // save it in your DB first
const order = await s2t.orders.buy({
  orderId,
  packId: packs[0].id,
  quantity: 1,
  expectedPrice: price.price,                                       // the exact price you showed
  fields: { player_id: '123456789' },
});
const done = await s2t.orders.wait(order.id);                       // completed | refunded | partial
```

### Python

```python
import os, uuid
from shop2topup import Shop2Topup

s2t = Shop2Topup(api_key=os.environ["SHOP2TOPUP_API_KEY"])

price = s2t.catalog.price(pack_id)
player = s2t.players.check(pack_id=pack_id, player_id="123456789")
order_id = str(uuid.uuid4())                      # save it in your DB first
order = s2t.orders.buy(order_id=order_id, pack_id=pack_id, quantity=1,
                       expected_price=price.price, fields={"player_id": "123456789"})
done = s2t.orders.wait(order.id)
```

### Go

```go
c := shop2topup.New(os.Getenv("SHOP2TOPUP_API_KEY"))

price, err := c.Catalog.Price(ctx, packID)
player, err := c.Players.Check(ctx, shop2topup.CheckParams{PackID: packID, PlayerID: "123456789"})
orderID := shop2topup.NewOrderID()               // save it in your DB first
order, err := c.Orders.Buy(ctx, shop2topup.BuyParams{
    OrderID: orderID, PackID: packID, Quantity: 1,
    ExpectedPrice: price.Price, Fields: map[string]string{"player_id": "123456789"},
})
done, err := c.Orders.Wait(ctx, order.ID, nil)
```

### PHP

```php
$s2t = new Shop2Topup\Client(getenv('SHOP2TOPUP_API_KEY'));

$price  = $s2t->catalog->price($packId);
$player = $s2t->players->check(packId: $packId, playerId: '123456789');
$orderId = Shop2Topup\Client::newOrderId();      // save it in your DB first
$order = $s2t->orders->buy(orderId: $orderId, packId: $packId, quantity: 1,
                           expectedPrice: $price->price, fields: ['player_id' => '123456789']);
$done  = $s2t->orders->wait($order->id);
```

---

## 4. Money

- Every amount is a **six-decimal USD string**: `"0.950000"`. Keep it a string or a decimal type (`Decimal` in Python, a decimal library in Node/Go/PHP). Never a float.
- `pack.price` in lists is a guide for browsing, refreshed often. `catalog.price(packId)` is the exact price you will be charged right now: **show that one at checkout and send that one as `expectedPrice`.**
- **Price guard.** Pass the exact price you showed your buyer as `expectedPrice`. If our price went up since, the order is refused with `PRICE_INCREASED` and nothing is charged; the error tells you the new price (`err.currentPrice`) when your account can see prices (it is `null` while your prices are hidden, see below). Show it to your buyer and ask again. The SDK never fills this in for you. A lower price is charged at the lower price: `expectedPrice` is a ceiling.
- `pack.price` is `null` (and `pack.pricesLocked` true) when your account's prices are hidden: reload your wallet once.

---

## 5. Orders

### Never pay twice

`orderId` is a UUID **you** choose. One `orderId` can make one order, ever.

1. Make the id and save it in your database with your own order, **before** calling `buy`.
2. Call `buy` with it. If the network fails, the SDK retries with the same id on its own.
3. If your process crashes or restarts, **read the saved id first**: `orders.get(savedId)`. Found: that is your order (it was charged once). `ORDER_NOT_FOUND`: call `buy` again with the **same saved id**. (Calling `buy` again with the same id is also safe: if the first call went through you get that order back, `order.alreadyExisted` true. But the server checks the price and stock before it checks the id, so a resumed `buy` can be refused, for example with `PRICE_INCREASED`, even though the first order exists. Hence: read first.)

Never make a new id to "retry" a purchase: that is a new purchase.

**When may I use a new id?** Retrying with the same `orderId` is always safe. `err.orderMayExist` speaks only for **the call that raised it**: `false` means that call made no order (the server refused with a 4xx such as `INSUFFICIENT_BALANCE`, `PLAYER_NOT_FOUND`, `OUT_OF_STOCK`, or the SDK refused before sending); `true` (network error, `TIMEOUT`, a 5xx, `CHECK_ORDER`) means it may have: keep the id and call `buy` again later, or `orders.get(orderId)`. If the same id was sent before (an earlier run, before a crash), a refusal now proves nothing about that earlier attempt: `orders.get(orderId)` decides. Make a new id only when this id was never sent before, or when `orders.get` says `ORDER_NOT_FOUND` and you really want a different purchase.

A buyer who buys the same pack for the same player again is a **new purchase**: a new order in your shop, a new `orderId`.

### Statuses

| `order.status` | Meaning | Final? |
|---|---|---|
| `pending` | being delivered | no — keep waiting |
| `completed` | everything delivered (gift codes in `order.codes`) | yes |
| `refunded` | nothing delivered, the money is back in your wallet | yes |
| `partial` | some delivered, the rest refunded — see "Codes" and "How much came back?" below | yes |

A top-up order of `quantity` N has N **units**, each delivered on its own: `order.units` lists them and `order.summary` counts them (`completed + pending + refunded = total`). Gift cards from our stock have no units (`order.units` empty, `order.summary` null). Some gift-card packs are delivered per unit, like top-ups: they have units, so do not decide from `pack.type`.

**Codes.** When an order is `completed`, all its codes are in `order.codes`. On `partial`, gift cards from stock have their delivered codes in `order.codes`; packs delivered per unit have them in each unit (`order.units[i].codes`). Collect from both.

A top-up that fails at the supplier stays `pending` until it is refunded automatically; this can take from under an hour to several hours. There is no "failed" status: money is either delivered or back in your wallet.

**How much came back?** `order.charged` always shows what was charged at creation. When the order is `refunded`, all of it is back in your wallet. When it is `partial` and has units, the refunded part is the sum of `unit.amount` over units with status `refunded`. A gift-card order without units shows no itemised amount: the codes not delivered (quantity minus delivered codes) were refunded to your wallet.

### Waiting

- `orders.wait(id)` checks after 2 s, then every 20 s (the API allows 3 checks a minute per order), and returns when the order is final. Default limit 10 minutes, then `WAIT_TIMEOUT` (with the last seen order in `err.order`) — the order is not lost; check it later. The last check can end a little after the limit (one read).
- Many orders: `orders.waitMany(ids)` uses one call for up to 50 orders. `orders.getMany(ids)` takes any number of ids, 50 per call; past 100 ids it waits for the API's limit (2 calls a minute) between calls, so 300 ids take about 2 minutes.

Recommended pattern for a shop:
1. After `buy`, call `orders.wait(id, { timeout: 120 })` while your buyer is on the page — most orders finish here.
2. If it times out, tell the buyer "processing" and leave the order `pending` in your database.
3. A **webhook** updates it when it finishes (top-ups and gift cards, §8).
4. A scheduled job (every few minutes) calls `orders.getMany` for orders still `pending` in your database — this catches missed webhooks and late refunds.

---

## 6. Errors

Every refusal is one error type with `code`, `action`, `retryable`, `retryAfter`, `details`, `status` (HTTP; 0 when no answer came back) and `orderMayExist` (see §5). Branch on `action` (or `code` for the ones you care about), never on `message`.

| `action` | Do this |
|---|---|
| `FIX_INPUT` | the request is wrong: fix it (field, quantity, player id) and try again |
| `TOP_UP` | reload your wallet |
| `CHOOSE_OTHER` | this player can't get this pack (wrong region, offer already used): pick another pack |
| `RETRY_SOON` | try the same request again after `retryAfter` seconds (the SDK already did, up to its limit) |
| `RETRY_LATER` | temporarily unavailable (out of stock, check service down): try later |
| `CHECK_ORDER` | the order may exist: `orders.get(orderId)` before anything else |
| `CONTACT_SUPPORT` | retrying won't help |
| `NONE` | nothing to do (for example a category that needs no fields) |

A wrong, missing or replaced API key arrives as `INVALID_API_KEY` / `MISSING_API_KEY` (HTTP 401) with action `FIX_INPUT`: alert yourself to check the key. (`SIGN_IN` exists in the list of actions but the reseller API does not send it.)

The codes you will meet most:

| Code | When | What to tell your buyer / do |
|---|---|---|
| `PLAYER_NOT_FOUND` | the game says this player id does not exist | ask them to check the id |
| `REGION_MISMATCH` | player is in a region this pack can't serve (`details` has the region) | offer the pack for their region |
| `PLAYER_CHECK_UNAVAILABLE` | we can't check this game's players right now; the id was **not** rejected | try again in a few minutes |
| `INSUFFICIENT_BALANCE` | wallet too low | reload |
| `OUT_OF_STOCK` | not enough stock for this quantity right now (there may be fewer) | try fewer, later, or another pack |
| `INSUFFICIENT_STOCK` | some packs only: fewer left than asked (`err.availableQuantity`) | order fewer |
| `PRICE_INCREASED` | price went up since you showed it (`err.currentPrice`; `null` while your prices are hidden) | show the new price, ask again |
| `PRODUCT_UNAVAILABLE` | pack can't be sold right now | later or another pack |
| `MISSING_REQUIRED_FIELD` | a field is missing (`details.field`) | ask the buyer for it |
| `DUPLICATE_ORDER` | that `orderId` was used | the SDK already turns this into "here is your order" inside `buy` |
| `RELOAD_REQUIRED` | prices hidden on this account | reload your wallet once |
| `RATE_LIMIT_EXCEEDED` | too many calls | the SDK waits on its own when the wait is short |

The full list (every code, HTTP status, action) is exported by each SDK as `ErrorCode` constants — see your SDK's README.

---

## 7. Limits

| Call | Limit |
|---|---|
| `catalog.games` / `catalog.categories` / `catalog.packs` / `catalog.find` | 2 a minute for each of the three lists; **the SDK keeps each list 5 minutes**, so call them as often as you like |
| `catalog.price` / `catalog.fields` | 600 a minute, shared |
| `orders.buy` | 600 a minute |
| `orders.get` | 3 a minute **per order** |
| `orders.getMany` / `orders.list` | 2 calls a minute (`getMany` waits between its own calls past 100 ids) |
| `account.get` | 60 a minute |
| `players.check` | a daily quota per account **and pack** (the 429 tells you the quota and when it resets, at midnight UTC) |

**The catalogue lists are kept for you (since 1.1.0).** `games`, `categories`, `packs` and `find` load a whole list once, keep it 5 minutes and filter it on your side: ten searches or ten category pages are one load. `pack.price` and `pack.inStock` in a list can therefore be up to 5 minutes old; `catalog.price(packId)` is always live, and the order is checked again when you place it. When a reload fails (a rate limit, a network problem), the old list is used for up to one hour. To change the time, set `catalogCache` (Python `catalog_cache`, Go `WithCatalogCache`), in seconds (Go: a duration); 0 asks the API on every call. The list is kept in memory, one per client: **make one client when your program starts, not one per request.** PHP forgets everything after each page, so the PHP SDK keeps the lists in a private folder of the system's temp folder (option `catalogCacheDir`); the files hold products and your prices, never your key. `games` in several languages: each `locale` is a list of its own.

---

## 8. Webhooks

We `POST` to your URL when an order of yours (placed with the API key) moves:

- **Top-up orders** (and packs delivered per unit): one message per unit delivered (`order.completed`) or refunded (`order.refunded`). The event name is about **that unit**; `event.order.status` is the status of the **whole** order at that moment — so `order.refunded` with status `pending` (other units still running) or `order.completed` with status `partial` are normal. Codes ride along only once the whole order is `completed`; on `partial`, read the order (`orders.get`) for each unit's codes.
- **Gift-card orders from stock**: one message when the order settles: `order.completed` when every code is delivered, `order.refunded` when it is refunded or partly delivered (status `partial`). The delivered codes are in `event.order.codes`, also on `partial`. No units, no summary, no player.

Always update your order from `event.order.status`, and only forwards (`pending` → final; never final → `pending`).

**Setup check.** When you save the webhook URL in your panel, we first send an unsigned check: a POST with the header `X-Shop2Topup-Event: webhook.test`, the body `{"event":"webhook.test","timestamp":"…"}` and **no** signature header. Answer it with any 2xx within 10 seconds and do nothing else, or the panel refuses the URL. The webhook secret is created only after this check passes, and every new save makes a new secret. Every other message is signed (the panel's *Test* button sends a signed `webhook.test` with a `message`): verify it.

What arrives (headers are case-insensitive, like every HTTP header):

```
POST /your/webhook/path
Content-Type: application/json
X-Shop2Topup-Signature: sha256=<64 hex chars: HMAC-SHA256 of the raw body with your webhook secret>
X-Shop2Topup-Event: order.completed
User-Agent: shop2topup-webhook/1.0

{"event":"order.completed","timestamp":"2026-12-02T10:00:00.000Z","data":{"order_id":"0b6f3c2e-6a51-4d7e-9a43-1f2d3c4b5a69","status":"completed","player_id":"123456789","player_name":"PlayerOne","subcategory_name":"FF 100 Diamonds","quantity":1,"charged_amount":"0.950000","currency":"USD","created_at":"2026-12-02T09:59:50.000Z","completed_at":"2026-12-02T10:00:00.000Z","sub_transaction_summary":{"total":1,"completed":1,"pending":0,"refunded":0,"failed":0,"retrying":0,"processing":0}}}
```

(`failed`, `retrying` and `processing` in the summary are always 0 and will be removed; the SDK's `order.summary` keeps the four real counts. A gift-card message has `"player_id":""`, `"player_name":null`, a `vouchers` list with `code`, `serial_number`, `expiry_date`, and no summary.)

`webhooks.verify` returns an event with `type` (`order.completed`, `order.refunded`, `webhook.test`), `sentAt`, `order` (the same `Order` model as `orders.get`, without `units`; `null` for `webhook.test`) and `message` (test event only).

```ts
// Express: the raw body is required — never re-serialise JSON before verifying
app.post('/shop2topup/webhook', express.raw({ type: 'application/json' }), (req, res) => {
  // The unsigned setup check when you save the URL: answer 2xx, do nothing.
  if (req.get('X-Shop2Topup-Event') === 'webhook.test' && !req.get('X-Shop2Topup-Signature')) {
    return res.sendStatus(200);
  }
  try {
    const event = s2t.webhooks.verify(req.body, req.get('X-Shop2Topup-Signature'),
                                      { secret: process.env.SHOP2TOPUP_WEBHOOK_SECRET });
    if (event.order) markOrder(event.order.id, event.order.status);   // safe to run twice
    res.sendStatus(200);
  } catch (err) {
    res.sendStatus(400);
  }
});
```

Rules:
- Verify on the **raw body bytes**. The SDK checks the HMAC-SHA256 signature in constant time and refuses messages older than 5 minutes (`tolerance`, in seconds). To replay an old recorded message in a test, pass `tolerance: 0` (turns the age check off; Go: `Tolerance: shop2topup.NoTimestampCheck`) or `now:` the message's own time — never in production.
- Save the new status first (one quick write, safe to run twice), then answer 2xx within 10 seconds, then do slow work (emails, delivery to your buyer). A 2xx ends the tries; an error answer makes us try again. Never answer 2xx before the status is saved.
- **Retries.** A delivery that does not get a 2xx within 10 seconds (network error, timeout, any other status, a redirect) is sent again 30 seconds later and then 1 minute after that: 3 tries in all. Each try carries the order's current status, a fresh timestamp and a new signature. A message still waiting 1 hour after it was queued is dropped.
- So the same message can arrive more than once, the same order can produce several messages (one per unit), and a message can arrive before your `buy` call has returned: look the order up by `event.order.id` (create it if you don't have it yet) and make the handler safe to run twice.
- When your server is down for more than a few minutes, the message is lost: keep the scheduled `orders.getMany` for orders still `pending` in your database (§5).

---

## 9. Your shop's order states

| Shop2Topup | Your shop |
|---|---|
| `pending` | processing |
| `completed` | completed — hand `order.codes` to the buyer for gift cards |
| `partial` | partly completed — deliver what arrived (codes from `order.codes` and from each unit, §5 "Codes"), refund the buyer the rest |
| `refunded` | cancelled / refunded — refund your buyer |

---

## 10. Go-live checklist

- [ ] Key only on the server, from an environment variable or secret store
- [ ] IP allowlist set to your server's outgoing IP
- [ ] `orderId` saved before `buy`, reused on any retry; after a crash, the saved id is read (`orders.get`) before anything else
- [ ] `expectedPrice` = the price shown to the buyer
- [ ] Money kept as strings / decimals end to end
- [ ] Form built from `catalog.fields`, not hard-coded per game
- [ ] Player name shown to the buyer before paying (top-ups)
- [ ] Webhook receiver answers the unsigned setup check (2xx, nothing else), verifies everything else on the raw body, saves before answering, and is safe to run twice
- [ ] Partial orders: codes collected from `order.codes` and from each unit
- [ ] A scheduled job that re-checks your orders still `pending` (`orders.getMany`)
- [ ] Wallet balance watched (`account.get`) so you reload before it runs out
