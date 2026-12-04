"""Shop2Topup webhook receiver for FastAPI.

    pip install shop2topup fastapi uvicorn
    SHOP2TOPUP_WEBHOOK_SECRET=<secret from the panel> uvicorn fastapi_webhook:app --port 8000

Verify on the raw body (``await request.body()``), answer fast, be safe to run twice.

Setup check: when the URL is saved in the panel, an unsigned ``webhook.test`` (no signature header) comes first:
answer 2xx and do nothing else. Every other message is signed and verified. Save the new status first (one quick
write, safe to run twice), then answer 2xx within 10 s, then do slow work. A delivery without a 2xx is tried again
(3 tries in all: now, +30 s, +1 min; dropped 1 h after it was queued), so the same message can arrive more than
once. Top-ups send one message per unit delivered or refunded; gift cards one message when the order settles
(``order.refunded`` also for ``partial``, the delivered codes in ``event.order.codes``).
"""

import os

from fastapi import FastAPI, Request, Response

from shop2topup import Shop2TopupError, verify_webhook

app = FastAPI()
SECRET = os.environ.get("SHOP2TOPUP_WEBHOOK_SECRET")

# order id -> last status you stored (use your database)
ORDER_STATUS = {}
RANK = {"pending": 0, "partial": 1, "completed": 1, "refunded": 1}


@app.post("/shop2topup/webhook")
async def shop2topup_webhook(request: Request) -> Response:
    # Setup check: when you save the webhook URL in your panel, we first send an unsigned check (header
    # X-Shop2Topup-Event: webhook.test, body {"event":"webhook.test","timestamp":"..."}, no signature header).
    # Answer it with any 2xx within 10 s and do nothing else, or the panel refuses the URL. The webhook
    # secret is created only after this check passes. Every other message is signed: verify it.
    if request.headers.get("X-Shop2Topup-Event") == "webhook.test" and not request.headers.get("X-Shop2Topup-Signature"):
        return Response(status_code=200)

    raw = await request.body()
    try:
        event = verify_webhook(raw, request.headers.get("X-Shop2Topup-Signature"), secret=SECRET)
    except Shop2TopupError as err:
        return Response(content=err.code, status_code=400)

    if event.type == "webhook.test":  # the panel's signed "Test" send (verified above)
        return Response(status_code=200)

    if event.order is not None:
        old = ORDER_STATUS.get(event.order.id, "pending")
        if RANK.get(event.order.status, 0) >= RANK.get(old, 0):   # only move forward
            ORDER_STATUS[event.order.id] = event.order.status
    return Response(status_code=200)
