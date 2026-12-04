"""Quick start: find a pack, show its price, check the player, buy, wait.

    SHOP2TOPUP_API_KEY=<keyId>.<secret> python examples/quickstart.py "free fire" 123456789

This spends real money from your wallet when you answer "y".
"""

import sys

from shop2topup import Shop2Topup, Shop2TopupError, new_order_id


def main() -> int:
    search = sys.argv[1] if len(sys.argv) > 1 else "free fire"
    player_id = sys.argv[2] if len(sys.argv) > 2 else "123456789"

    s2t = Shop2Topup()  # key from SHOP2TOPUP_API_KEY
    print("wallet:", s2t.account.get().balance)

    packs = [p for p in s2t.catalog.find(search, type="topup") if p.in_stock]
    if not packs:
        print("no top-up pack in stock matches", repr(search))
        return 1
    pack = packs[0]

    price = s2t.catalog.price(pack.id)                       # the exact price, a Decimal
    fields = s2t.catalog.fields(pack.category_id) if pack.category_id else []
    print("pack:", pack.name, "| price:", price.price, "USD | fields:", [f.name for f in fields])

    player = s2t.players.check(pack_id=pack.id, player_id=player_id)
    if player.needed:
        print("player:", player.player_name, player.region or "")

    if input("buy it? [y/N] ").strip().lower() != "y":
        return 0

    order_id = new_order_id()                                # save it in your DB first
    # After a crash, read the saved id first (orders.get); ORDER_NOT_FOUND -> buy again with the SAME id.
    try:
        order = s2t.orders.buy(order_id=order_id, pack_id=pack.id, quantity=1,
                               expected_price=price.price, fields={"player_id": player_id})
    except Shop2TopupError as err:
        if err.is_price_increased():
            print("price went up to", err.current_price, "- show it to the buyer and ask again")
        else:
            print("refused:", err.code, "->", err.action)
        return 1

    print("order", order.id, order.status, "charged", order.charged)
    try:
        done = s2t.orders.wait(order.id, on_update=lambda o: print("  ...", o.status))
    except Shop2TopupError as err:
        if err.code == "WAIT_TIMEOUT":
            print("still pending; check it later with orders.get(%r)" % order.id)
            return 0
        raise
    # Codes: all in done.codes when completed; on partial, packs delivered per unit have theirs in each unit's codes.
    codes = list(dict.fromkeys([c.code for c in done.codes] + [c.code for u in done.units for c in u.codes]))
    print("final:", done.status, codes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
