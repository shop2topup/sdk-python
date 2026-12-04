"""Shop2Topup Reseller API SDK for Python.

    import os
    from shop2topup import Shop2Topup, new_order_id

    s2t = Shop2Topup(api_key=os.environ["SHOP2TOPUP_API_KEY"])
    price = s2t.catalog.price(pack_id)
    order_id = new_order_id()                    # save it in your DB first
    order = s2t.orders.buy(order_id=order_id, pack_id=pack_id,
                           expected_price=price.price, fields={"player_id": "123456789"})
    done = s2t.orders.wait(order.id)

Guide: https://github.com/shop2topup/sdk-python (docs/GUIDE.md).
"""

from ._util import new_order_id
from ._version import __version__
from .async_client import AsyncShop2Topup
from .client import Shop2Topup
from .error_codes import ErrorCode
from .errors import Shop2TopupError
from .models import (
    FINISHED_STATUSES,
    Account,
    Category,
    Code,
    Field,
    Game,
    Order,
    OrderBatch,
    OrderPage,
    Pack,
    PackPrice,
    PlayerCheck,
    Summary,
    Unit,
    WaitManyResult,
    WebhookEvent,
)
from .transport import TransportError, TransportTimeout
from .webhooks import EVENT_HEADER, SIGNATURE_HEADER, verify_webhook

__all__ = [
    "__version__",
    "Shop2Topup",
    "AsyncShop2Topup",
    "Shop2TopupError",
    "ErrorCode",
    "new_order_id",
    "verify_webhook",
    "SIGNATURE_HEADER",
    "EVENT_HEADER",
    "TransportError",
    "TransportTimeout",
    "FINISHED_STATUSES",
    "Account",
    "Category",
    "Code",
    "Field",
    "Game",
    "Order",
    "OrderBatch",
    "OrderPage",
    "Pack",
    "PackPrice",
    "PlayerCheck",
    "Summary",
    "Unit",
    "WaitManyResult",
    "WebhookEvent",
]
