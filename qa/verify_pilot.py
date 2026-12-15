import asyncio, datetime, hashlib, hmac, json, os
from dataclasses import replace
from unittest.mock import patch
import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import payments
from pilot import Pilot, make_ingress
from verify import db, dbx, hid, did, check, pin, doc, admin, clock, qs, patient, Gateway, orders, entities, main, decide

clock[0]=datetime.datetime(2026,12,14,10,tzinfo=clock[0].tzinfo)
decide("approved")
check('PUT','/api/doctor/update/'+did,headers=pin,json=dict(doc,opd_fees=20))
bearer="ab"*32
ref="zp_" + "12"*16
cfg=Pilot(hid, did, "acc_fixture01", ref, hashlib.sha256(bearer.encode()).hexdigest(), int(clock[0].timestamp())+60, "test")
from bson import ObjectId
asyncio.run(db.hospitals.update_one({"_id":ObjectId(hid)},{"$set":{"linked_account_id":cfg.recipient}}))
os.environ.update(RAZORPAY_KEY_ID="rzp_test_fixture01", ZIVO_BOOKING_FEE_CLINIC_IDS=hid)
app=FastAPI()
payments.install(app, dbx, main.payment_today, main.payment_daily_key, main.payment_india_now, pilot=cfg)
api=TestClient(app)
start="/api/v2/payment/start"
status="/api/v2/payment/status/"+ref
body=dict(patient,mobile="pilot-fixture")
headers={"Authorization":"Bearer "+bearer, "Idempotency-Key":"pilot-retry", "X-Zivo-Accepted-Price":"booking-v1:2000:100:2100"}
payment={"id":"pay_fixture01","order_id":"order_pilot01","amount":2100,"status":"captured","currency":"INR"}

class PilotGateway(Gateway):
    async def request(self, method, url, json=None):
        if url.endswith("/orders"):
            orders.append(json)
            return httpx.Response(200,json={"id":payment["order_id"]})
        if url.endswith("/"+payment["id"]):
            return httpx.Response(200,json=payment)
        return httpx.Response(200,json={"transfers":{"items":[]}})

with patch.object(payments.httpx,"AsyncClient",PilotGateway):
    n=len(orders)
    assert api.post(start,json=body).status_code==404
    assert api.get(status).status_code==404
    assert api.post(start,json=dict(body,hospital_name="Wrong clinic"),headers=headers).status_code==409
    assert api.post(start,json=dict(body,doctor_name="Wrong doctor"),headers=headers).status_code==400
    assert api.post(start,json=body,headers={**headers,"X-Zivo-Accepted-Price":"wrong"}).status_code==409
    os.environ["RAZORPAY_KEY_ID"]="rzp_live_fixture01"
    assert api.post(start,json=body,headers=headers).status_code==503
    os.environ["RAZORPAY_KEY_ID"]="rzp_test_fixture01"
    assert len(orders)==n
    good=api.post(start,json=body,headers=headers)
    assert good.status_code==200,good.text
    quote=good.json()
    assert (quote["total"],quote["hospital_fee"],quote["reference"],quote["checkout_expires_at"])==(2100,2000,ref,cfg.deadline)
    assert "recovery_token" not in quote
    assert orders[-1]["receipt"]==ref and orders[-1]["transfers"]==[{"account":cfg.recipient,"amount":2000,"currency":"INR"}]
    assert api.post(start,json=body,headers=headers).json()["order_id"]==payment["order_id"]
    assert api.post(start,json=dict(body,mobile="second-pilot-person"),headers=headers).status_code==409
    assert len(orders)==n+1
    assert main.app is not app and check("GET",status,404)
    raw=json.dumps({"event":"payment.captured","payload":{"payment":{"entity":payment}}}, separators=(", ", ": ")).encode()
    def signature(data):
        return hmac.new(b'fixture-hook',data,hashlib.sha256).hexdigest()
    passed=[]
    lookups=[]
    async def lookup(oid):
        lookups.append(oid)
        if oid=="order_unclear01":
            raise HTTPException(503,"Unavailable")
        return {"id":oid,"receipt":ref if oid=="order_race01" else "old_receipt"}
    async def current(data,h):
        passed.append(("current",data,h))
        return httpx.Response(200,json={"ok":True})
    async def candidate(data,h):
        passed.append(("pilot",data,h))
        if json.loads(data)["payload"]["payment"]["entity"]["order_id"]==payment["order_id"]:
            return api.post("/api/v2/payment/webhook",content=data,headers=h)
        return httpx.Response(503,json={"detail":"Pilot asks for retry"})
    ingress=TestClient(make_ingress(cfg,dbx,secret="fixture-hook",lookup_order=lookup,send_current=current,send_pilot=candidate))
    hook="/api/v2/payment/webhook"
    assert ingress.post(hook,content=raw).status_code==401 and not passed
    for _ in range(2):
        assert ingress.post(hook,content=raw,headers={"X-Razorpay-Signature":signature(raw),"X-Razorpay-Event-Id":"evt_fixture01"}).status_code==200
    assert len(passed)==2 and all((which,data)==("pilot",raw) for which,data,_ in passed)
    assert passed[0][2]["x-razorpay-event-id"]=="evt_fixture01"
    assert asyncio.run(db.appointments.count_documents({"payment_id":payment["id"]}))==1
    result=api.get(status,headers=headers).json()
    assert result["state"]=="confirmed" and result["ticket"] is None and result["token_no"] is not None
    for oid,http,expected in [("order_legacy01",200,"current"),("order_race01",503,"pilot"),("order_unclear01",503,None)]:
        e=raw.replace(payment["order_id"].encode(),oid.encode())
        count=len(passed)
        assert ingress.post(hook,content=e,headers={"X-Razorpay-Signature":signature(e)}).status_code==http
        assert (passed[-1][0] if len(passed)>count else None)==expected
    assert api.post(start,json=dict(body,mobile="late"),headers=headers).status_code==409
assert lookups==["order_legacy01","order_race01","order_unclear01"]
print("PASS: private, exact ₹21 pilot; one order, authentic webhook isolation, one Paid token, no patient details in status.")

from pilot_runtime import create_runtime
real_client = httpx.AsyncClient
cfg2=replace(cfg,reference="zp_"+"23"*16)
payment["order_id"]="order_other02"
payment["id"]="pay_other02"
def combined_client(*args, **kw):
    return real_client(*args,**kw) if "transport" in kw else PilotGateway(**kw)
app2=create_runtime(cfg2,dbx,today=main.payment_today,daily_key=main.payment_daily_key,
    india_now=main.payment_india_now,secret="fixture-hook",lookup_order=lookup,send_current=current)
client=TestClient(app2)
with patch.object(payments.httpx,"AsyncClient",combined_client):
    assert client.get("/docs").status_code==404
    assert client.post(start,json=body,headers=headers).status_code==404
    assert client.get("/zivo-pilot/status").status_code==404
    assert client.get("/zivo-pilot/status",headers=headers).json()=={"state":"not_started"}
    nativeheaders={**headers,"Idempotency-Key":"f0"*16}
    assert client.post("/zivo-pilot/start",headers=nativeheaders,content=b"["+b" "*8192).status_code==413
    r=client.post("/zivo-pilot/start",headers=nativeheaders,json=dict(body,mobile="private-fixture2"))
    assert r.status_code==200,r.text
    assert set(r.json())=={"key_id","order_id","checkout_expires_at","total","hospital_fee","zivo_fee"}
    e=json.dumps({"event":"payment.captured","payload":{"payment":{"entity":payment}}}).encode()
    for _ in range(2):
        assert client.post(hook,content=e,headers={"X-Razorpay-Signature":signature(e)}).status_code==200
    r=client.get("/zivo-pilot/status",headers=headers)
    assert r.headers["cache-control"]=="no-store"
    assert set(r.json())=={"state","token_no","settlement_status"} and r.json()["state"]=="confirmed"
    assert asyncio.run(db.appointments.count_documents({"payment_id":payment["id"]}))==1
print("PASS: native-facing endpoints cannot expose patient data or unrestricted checkout.")
