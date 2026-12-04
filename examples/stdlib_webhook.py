"""Shop2Topup webhook receiver with the standard library only (``http.server``, no framework).

    pip install shop2topup
    SHOP2TOPUP_WEBHOOK_SECRET=<secret from the panel> python stdlib_webhook.py

What arrives (GUIDE.md section 8): ``POST``, ``Content-Type: application/json``,
``X-Shop2Topup-Signature: sha256=<hex HMAC-SHA256 of the raw body>``, ``X-Shop2Topup-Event: order.completed``,
body ``{"event": "order.completed", "timestamp": "...", "data": {"order_id": "...", "status": "completed", ...}}``.

Verify the raw body bytes exactly as read from the socket, answer within 10 s, be safe to run twice.

Setup check: when the URL is saved in the panel, an unsigned ``webhook.test`` (no signature header) comes first:
answer 2xx and do nothing else. Every other message is signed and verified. Save the new status first (one quick
write, safe to run twice), then answer 2xx within 10 s, then do slow work. A delivery without a 2xx is tried again
(3 tries in all: now, +30 s, +1 min; dropped 1 h after it was queued), so the same message can arrive more than
once. Top-ups send one message per unit delivered or refunded; gift cards one message when the order settles
(``order.refunded`` also for ``partial``, the delivered codes in ``event.order.codes``).
"""

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict

from shop2topup import Shop2TopupError, verify_webhook

SECRET = os.environ.get("SHOP2TOPUP_WEBHOOK_SECRET")
PATH = "/shop2topup/webhook"
MAX_BODY = 1024 * 1024  # a webhook body is a few kB; refuse anything huge
FINAL = ("completed", "refunded", "partial")

# order id -> last status you stored (use your database)
ORDER_STATUS: Dict[str, str] = {}


class WebhookHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 (http.server naming)
        if self.path != PATH:
            self._answer(404, b"")
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._answer(413, b"")
            return
        raw = self.rfile.read(length)  # the exact signed bytes: never json.loads + json.dumps them

        # Setup check: when you save the webhook URL in your panel, we first send an unsigned check (header
        # X-Shop2Topup-Event: webhook.test, body {"event":"webhook.test","timestamp":"..."}, no signature header).
        # Answer it with any 2xx within 10 s and do nothing else, or the panel refuses the URL. The webhook
        # secret is created only after this check passes. Every other message is signed: verify it.
        if self.headers.get("X-Shop2Topup-Event") == "webhook.test" and not self.headers.get("X-Shop2Topup-Signature"):
            self._answer(200, b"ok")
            return

        try:
            # Header names are case-insensitive; self.headers.get() handles that.
            event = verify_webhook(raw, self.headers.get("X-Shop2Topup-Signature"), secret=SECRET)
        except Shop2TopupError as err:
            self._answer(400, err.code.encode("ascii"))
            return

        if event.type == "webhook.test":
            print("test webhook:", event.message)  # the panel's signed "Test" send (verified above)
        elif event.order is not None:
            # Top-ups: one message per unit delivered or refunded; gift cards: one message when the order
            # settles. event.order.status is the WHOLE order's status at that moment (a top-up's order.refunded
            # can say pending while other units still run). Update idempotently (a delivery can repeat) and
            # move forward only. The message can arrive before your orders.buy call returned: save order_id
            # before buying.
            if ORDER_STATUS.get(event.order.id) in (None, "pending") and event.order.status in FINAL:
                ORDER_STATUS[event.order.id] = event.order.status
                print("order %s -> %s" % (event.order.id, event.order.status))
        self._answer(200, b"ok")

    def _answer(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 (stdlib signature)
        pass  # keep request lines (and their headers) out of the logs


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 8000), WebhookHandler)
    print("listening on http://127.0.0.1:8000" + PATH)
    server.serve_forever()
