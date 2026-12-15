"""Isolated AWS-facing runtime; production cutover is separate from packaging."""
import json
import os
import re

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
import httpx

from pilot import Pilot, make_ingress
from payments import install

LEGACY = "http://127.0.0.1:8012/api/v2/payment/webhook"
WPATH = "/api/v2/payment/webhook"
MAX_START = 8192


def create_runtime(cfg, db, *, today, daily_key, india_now, secret, lookup_order, send_current):
    """Expose only private start, private status and the single signed webhook."""
    inner = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    install(inner, db, today, daily_key, india_now, pilot=cfg)
    transport = httpx.ASGITransport(app=inner)

    async def pay_hook(raw, headers):
        async with httpx.AsyncClient(transport=transport, base_url="http://private-zivo") as client:
            return await client.post(WPATH, content=raw, headers=headers)

    app = make_ingress(cfg, db, secret=secret, lookup_order=lookup_order,
                       send_current=send_current, send_pilot=pay_hook)

    def response(r, allowed=None):
        content = r.content
        if r.is_success and allowed is not None:
            content = json.dumps({k:v for k,v in r.json().items() if k in allowed}).encode()
        return Response(content, status_code=r.status_code, media_type="application/json",
                        headers={"Cache-Control":"no-store", "X-Robots-Tag":"noindex"})

    @app.post("/zivo-pilot/start")
    async def start(request: Request):
        cfg.authorize(request, india_now(), starting=True)
        key = request.headers.get("idempotency-key", "")
        if not re.fullmatch(r"[a-f0-9-]{32,64}", key):
            raise HTTPException(400, "Invalid checkout retry key")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_START:
                raise HTTPException(413, "Booking details too large")
            data.extend(chunk)
        try:
            if not isinstance(json.loads(data), dict):
                raise ValueError
        except (TypeError, ValueError, UnicodeError):
            raise HTTPException(400, "Invalid booking details") from None
        headers = {name:request.headers[name] for name in (
            "authorization", "idempotency-key", "x-zivo-accepted-price"
        ) if name in request.headers}
        headers["content-type"]="application/json"
        async with httpx.AsyncClient(transport=transport, base_url="http://private-zivo") as client:
            r=await client.post("/api/v2/payment/start",content=bytes(data),headers=headers)
        return response(r, {"key_id","order_id","checkout_expires_at","total","hospital_fee","zivo_fee"})

    @app.get("/zivo-pilot/status")
    async def status(request: Request):
        cfg.authorize(request, india_now(), starting=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://private-zivo") as client:
            r=await client.get("/api/v2/payment/status/"+cfg.reference,
                               headers={"authorization":request.headers["authorization"]})
        if r.status_code==404:
            return Response('{"state":"not_started"}',media_type="application/json",
                            headers={"Cache-Control":"no-store"})
        return response(r, {"state","token_no","settlement_status"})

    return app


def aws_factory():
    """Build the runtime only from operator-provided environment; never print secrets."""
    import main
    vals = {name:os.environ["ZIVO_PILOT_"+name.upper()] for name in (
        "clinic_id","doctor_id","recipient","reference","bearer_digest","deadline","mode",
    )}
    vals["deadline"]=int(vals["deadline"])
    cfg = Pilot(**vals)
    if main.db is None:
        raise RuntimeError("Pilot database unavailable")
    key=os.environ["RAZORPAY_KEY_ID"]
    api_secret=os.environ["RAZORPAY_KEY_SECRET"]
    secret=os.environ["RAZORPAY_WEBHOOK_SECRET"]
    if (not re.fullmatch("rzp_"+cfg.mode+r"_[A-Za-z0-9]{6,64}",key)
            or not api_secret or not secret):
        raise RuntimeError("Payment mode or credentials invalid")

    async def lookup(oid):
        try:
            async with httpx.AsyncClient(timeout=8,auth=(key,api_secret),trust_env=False) as client:
                r=await client.get("https://api.razorpay.com/v1/orders/"+oid)
                r.raise_for_status()
                data=r.json()
                if not isinstance(data,dict): raise ValueError
                return data
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503,"Order route not yet resolved") from None

    async def forward(raw,headers):
        try:
            async with httpx.AsyncClient(timeout=20,trust_env=False) as client:
                return await client.post(LEGACY,content=raw,headers=headers)
        except httpx.HTTPError:
            raise HTTPException(503,"Existing payment handler unavailable") from None

    return create_runtime(cfg, main.db, today=main.payment_today, daily_key=main.payment_daily_key,
        india_now=main.payment_india_now,secret=secret, lookup_order=lookup, send_current=forward)
