"""Opt-in single-order pilot. No app or upstream is deployed by importing this module."""
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import re

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

ORDER = re.compile(r"order_[A-Za-z0-9]{6,64}")
MAX_BODY = 256 * 1024


@dataclass(frozen=True)
class Pilot:
    clinic_id: str
    doctor_id: str
    recipient: str
    reference: str
    bearer_digest: str
    deadline: int
    mode: str

    def __post_init__(self):
        for regex, value in [
            (r"[0-9a-f]{24}", self.clinic_id), (r"[0-9a-f]{24}", self.doctor_id),
            (r"acc_[A-Za-z0-9]{8,64}", self.recipient),
            (r"zp_[0-9a-f]{32}", self.reference), (r"[0-9a-f]{64}", self.bearer_digest),
            (r"test|live", self.mode),
        ]:
            if not re.fullmatch(regex, value):
                raise ValueError("Invalid pilot configuration")
        if not isinstance(self.deadline, int) or not self.deadline > 0:
            raise ValueError("Invalid pilot expiry")

    def authorize(self, request, now, *, starting):
        auth = request.headers.get("authorization", "")
        if not re.fullmatch(r"Bearer [0-9a-f]{64}", auth) or not hmac.compare_digest(
            hashlib.sha256(auth[7:].encode()).hexdigest(), self.bearer_digest
        ):
            raise HTTPException(404, "Not found")
        if starting and now.timestamp() >= self.deadline:
            raise HTTPException(409, "Pilot booking window closed")
        if starting and not re.fullmatch("rzp_" + self.mode + r"_[A-Za-z0-9]{6,64}", os.getenv("RAZORPAY_KEY_ID", "")):
            raise HTTPException(503, "Pilot payment mode mismatch")

    def validate_price(self, price, now):
        if now.timestamp() >= self.deadline:
            raise HTTPException(409, "Pilot booking window closed")
        if (price.get("pricing_model"), price.get("hospital_fee"), price.get("zivo_fee"), price.get("amount")) != (
            "booking-v1", 2000, 100, 2100
        ):
            raise HTTPException(409, "Pilot quote changed; no order started")

    async def require_provider_receipt(self, order_id, gateway):
        if not isinstance(order_id, str) or not ORDER.fullmatch(order_id):
            raise HTTPException(400, "Invalid order")
        order = await gateway("GET", "orders/" + order_id)
        if order.get("id") != order_id or order.get("receipt") != self.reference:
            raise HTTPException(409, "Order is not assigned to the pilot")


def make_ingress(pilot, db, *, secret, lookup_order, send_current, send_pilot):
    """One signed public webhook, dispatching raw bytes to only one handler.

    Existing events go to the existing service. A tagged intent always goes to the
    candidate. Missing mapping needs a matching provider lookup; failures are retryable.
    """
    if not secret:
        raise ValueError("Webhook secret required")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/api/v2/payment/webhook")
    async def ingress(request: Request):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_BODY:
                raise HTTPException(413, "Webhook too large")
            data.extend(chunk)
        raw = bytes(data)
        signature = request.headers.get("x-razorpay-signature", "")
        if not re.fullmatch(r"[0-9a-f]{64}", signature) or not hmac.compare_digest(
            hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(), signature
        ):
            raise HTTPException(401, "Invalid webhook signature")
        try:
            event = json.loads(raw)
            if not isinstance(event, dict):
                raise ValueError
            kind = event.get("event")
            order_id = (
                event["payload"]["payment"]["entity"].get("order_id")
                if kind in ("payment.captured", "payment.failed") else None
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(400, "Invalid signed event") from None
        handler = send_current
        if order_id:
            if not isinstance(order_id, str) or not ORDER.fullmatch(order_id):
                raise HTTPException(400, "Invalid order")
            record = await db.payment_intents.find_one({"order_id": order_id}, {"deployment_pilot": 1})
            if record is None:
                # Handles a provider notification racing the Mongo order mapping update.
                order = await lookup_order(order_id)
                if order.get("id") != order_id or not isinstance(order.get("receipt"), str) or not order["receipt"]:
                    raise HTTPException(503, "Order route not yet resolved")
                reference = order["receipt"]
                if reference.startswith("zp_"):
                    if reference != pilot.reference:
                        raise HTTPException(503, "Pilot handler not configured for this order")
                    handler = send_pilot
            elif record.get("deployment_pilot"):
                if record["deployment_pilot"] != pilot.reference:
                    raise HTTPException(503, "Pilot handler not configured for this order")
                handler = send_pilot
        headers = {"content-type": "application/json", "x-razorpay-signature": signature}
        event_id = request.headers.get("x-razorpay-event-id")
        if event_id and re.fullmatch(r"[A-Za-z0-9_-]{1,120}", event_id):
            headers["x-razorpay-event-id"] = event_id
        response = await handler(raw, headers)
        return Response(content=response.content, status_code=response.status_code, media_type="application/json")

    return app
