"""Shop2Topup webhook receiver for Flask.

    pip install shop2topup flask
    SHOP2TOPUP_WEBHOOK_SECRET=<secret from the panel> flask --app flask_webhook run --port 8000

Verify on the raw body (``request.get_data()``), answer fast, be safe to run twice.

Setup check: when the URL is saved in the panel, an unsigned ``webhook.test`` (no signature header) comes first:
answer 2xx and do nothing else. Every other message is signed and verified. Save the new status first (one quick
write, safe to run twice), then answer 2xx within 10 s, then do slow work. A delivery without a 2xx is tried again
(3 tries in all: now, +30 s, +1 min; dropped 1 h after it was queued), so the same message can arrive more than
once. Top-ups send one message per unit delivered or refunded; gift cards one message when the order settles
(``order.refunded`` also for ``partial``, the delivered codes in ``event.order.codes``).
"""

import os

from flask import Flask, request

from shop2topup import Shop2TopupError, verify_webhook

app = Flask(__name__)
SECRET = os.environ.get("SHOP2TOPUP_WEBHOOK_SECRET")

# order id -> last status you stored (use your database)
ORDER_STATUS = {}


@app.post("/shop2topup/webhook")
def shop2topup_webhook():
    # Setup check: when you save the webhook URL in your panel, we first send an unsigned check (header
    # X-Shop2Topup-Event: webhook.test, body {"event":"webhook.test","timestamp":"..."}, no signature header).
    # Answer it with any 2xx within 10 s and do nothing else, or the panel refuses the URL. The webhook
    # secret is created only after this check passes. Every other message is signed: verify it.
    if request.headers.get("X-Shop2Topup-Event") == "webhook.test" and not request.headers.get("X-Shop2Topup-Signature"):
        return "", 200

    try:
        event = verify_webhook(request.get_data(), request.headers.get("X-Shop2Topup-Signature"), secret=SECRET)
    except Shop2TopupError as err:
        return err.code, 400

    if event.order is not None and ORDER_STATUS.get(event.order.id) in (None, "pending"):
        ORDER_STATUS[event.order.id] = event.order.status        # only move forward
    return "", 200
