"""Entirely isolated Test Mode entry points for the full Android QA build."""
import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from bson import ObjectId
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from mongomock_motor import AsyncMongoMockClient
import payments

ZONE=ZoneInfo("Asia/Kolkata")
SYNTH={"state":"Rajasthan","city":"qa-city","hospital_name":"Zivo Test Clinic","doctor_name":"Test Doctor"}
PREFIX="/zivo-full-qa"
ALLOWED={
    ("GET","/api/v2/payment/quote"),("POST","/api/v2/payment/start"),
    ("POST","/api/v2/payment/native-checkout/claim"),("POST","/api/v2/payment/webhook"),
    ("GET","/api/v2/payment/status/{reference}"),("POST","/api/v2/payment/recovery-status"),
}

def factory():
    if any(os.getenv(k) for k in ("MONGO_URL","MONGODB_URI","MONGO_URI","DATABASE_URL")):
        raise RuntimeError("Android Test runtime refuses all production databases")
    config=payments.native_test_config()
    if config is None:raise RuntimeError("Android Test config only")
    hid,did=ObjectId(),ObjectId()
    os.environ["ZIVO_BOOKING_FEE_CLINIC_IDS"]=str(hid)
    backing=AsyncMongoMockClient()["zivo_full_android_test"]
    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self,*args): return None
        async def with_transaction(self,callback): return await callback(None)
    async def session():
        return Session()
    class SyntheticDB:
        client=SimpleNamespace(start_session=session)
        def __getattr__(self,name): return getattr(backing,name)
    db=SyntheticDB()
    async def fixture_activation(method,path,payload=None):
        if method=="GET" and path==f"accounts/{config[3]}/products/qa-fixture":
            return {"activation_status":"activated"}
        raise HTTPException(404,"Not a fixture")
    payments.route_request=fixture_activation
    def now(): return datetime.now(ZONE)
    def day(): return now().date().isoformat()
    def daily_key(city,hosp,doc,booking_date=None):
        return "_".join((city.strip().lower(),hosp.strip().lower(),doc.strip().lower(),booking_date or day()))
    inner=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    payments.install(inner,db,day,daily_key,now)
    @asynccontextmanager
    async def lifespan(_):
        await db.hospitals.insert_one({"_id":hid,"city":SYNTH["city"],"name":SYNTH["hospital_name"],
            "state":SYNTH["state"],"approval_status":"approved","linked_account_id":config[3],"product_id":"qa-fixture"})
        await db.doctors.insert_one({"_id":did,"city":SYNTH["city"],"hospital_name":SYNTH["hospital_name"],
            "name":SYNTH["doctor_name"],"opd_fees":20,"avg_time_per_patient":5,"is_available":True,
            "speciality":"Synthetic QA", "opd_timing":dict.fromkeys(("monday","tuesday","wednesday","thursday","friday","saturday","sunday"),"00:00 - 23:59")})
        yield
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
    app.add_middleware(CORSMiddleware,allow_origins=["https://appassets.androidplatform.net"],
        allow_methods=["GET","POST"],allow_headers=["Content-Type","Idempotency-Key","X-Zivo-Accepted-Price","X-Zivo-Native-QA","X-Zivo-Recovery","Authorization"],max_age=60)
    @app.get(PREFIX+"/api/health")
    def health(): return {"status":"ok","mode":"test"}
    @app.get(PREFIX+"/api/meta/states")
    def states(): return [SYNTH["state"]]
    @app.get(PREFIX+"/api/meta/cities")
    def cities(state:str=""): return [SYNTH["city"]] if state.lower() in ("",SYNTH["state"].lower()) else []
    @app.get(PREFIX+"/api/meta/hospitals")
    def hospitals(city:str=""):
        return [{"id":str(hid),"name":SYNTH["hospital_name"],"location":"Synthetic QA"}] if city.lower()==SYNTH["city"] else []
    @app.get(PREFIX+"/api/meta/doctors")
    def doctors(city:str="",hospital_name:str=""):
        return [{"id":str(did),"name":SYNTH["doctor_name"],"opd_fees":20,"is_available":True,"speciality":"Synthetic QA"}] if (
            city.lower()==SYNTH["city"] and hospital_name.casefold()==SYNTH["hospital_name"].casefold()) else []
    # Preserve the existing ASA callback semantics; keep the mock DB callback
    # serialized instead of claiming it provides real Atlas transactions.
    lock=asyncio.Lock()
    @app.middleware("http")
    async def protect(request,call_next):
        if request.url.path==PREFIX+"/api/v2/payment/webhook":
            async with lock:
                result=await call_next(request)
        else: result=await call_next(request)
        result.headers["Cache-Control"]="no-store"
        return result
    routes=0
    for route in inner.routes:
        for method in getattr(route,"methods",()):
            if (method,route.path) in ALLOWED:
                app.add_api_route(PREFIX+route.path,route.endpoint,methods=[method],include_in_schema=False)
                routes+=1
    if routes!=len(ALLOWED):
        raise RuntimeError("Unexpected full Android sandbox paths")
    return app
