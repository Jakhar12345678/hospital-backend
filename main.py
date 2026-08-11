import os
import io
import re
import asyncio
import datetime as dt
from typing import Any, Dict, List, Optional, Union
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Body, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict

try:
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo import ReturnDocument
    from bson import ObjectId
except Exception:
    AsyncIOMotorClient = None
    ReturnDocument = None
    ObjectId = None

try:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib import colors
    HAS_REPORTLAB = True
except Exception:
    HAS_REPORTLAB = False

IST = ZoneInfo("Asia/Kolkata")
APP_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(APP_DIR, "public")
ADMIN_KEY = (os.getenv("ADMIN_KEY") or "HospitalAdmin@2026!").strip().strip('"').strip("'")
MONGO_URI = os.getenv("MONGO_URI") or os.getenv("MONGODB_URI")

app = FastAPI(title="Hospital Token Management System", version="4.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

mongo_client = None
mongo_db = None
if AsyncIOMotorClient and MONGO_URI:
    try:
        mongo_client = AsyncIOMotorClient(MONGO_URI, serverSelectionTimeoutMS=2500, connectTimeoutMS=2500)
        db_from_uri = mongo_client.get_default_database()
        mongo_db = db_from_uri if db_from_uri is not None else mongo_client[os.getenv("MONGO_DB_NAME", "hospital_master_db")]
    except Exception as exc:
        print("Mongo initialization warning:", exc)

# Memory is only a local-development fallback when no MONGO_URI is configured.
mem_db: Dict[str, Any] = {
    "hospitals": [
        {"_id": "demo-h1", "city": "jaipur", "name": "SMS Hospital", "mobile": "9829012345", "password": "admin", "location": "JLN Marg, Jaipur", "map_url": "", "rghs": True, "pmjay": True, "verified": True},
        {"_id": "demo-h2", "city": "jaipur", "name": "Fortis Escorts Hospital", "mobile": "9829054321", "password": "admin", "location": "Malviya Nagar, Jaipur", "map_url": "", "rghs": False, "pmjay": False, "verified": True},
    ],
    "doctors": [
        {"_id": "demo-d1", "city": "jaipur", "hospital_name": "SMS Hospital", "name": "Dr. Ramesh Sharma", "speciality": "Cardiology", "avg_time_per_patient": 5, "opd_fees": 200, "is_available": True, "verified": True,
         "opd_timing": {"monday":"09:00 AM - 01:00 PM","tuesday":"09:00 AM - 01:00 PM","wednesday":"09:00 AM - 01:00 PM","thursday":"09:00 AM - 01:00 PM","friday":"09:00 AM - 01:00 PM","saturday":"09:00 AM - 01:00 PM","sunday":"Closed"}},
        {"_id": "demo-d2", "city": "jaipur", "hospital_name": "Fortis Escorts Hospital", "name": "Dr. S.K. Gupta", "speciality": "Orthopedics", "avg_time_per_patient": 5, "opd_fees": 200, "is_available": True, "verified": True,
         "opd_timing": {"monday":"09:30 AM - 02:30 PM","tuesday":"09:30 AM - 02:30 PM","wednesday":"09:30 AM - 02:30 PM","thursday":"09:30 AM - 02:30 PM","friday":"09:30 AM - 02:30 PM","saturday":"09:30 AM - 02:30 PM","sunday":"Closed"}},
    ],
    "appointments": [], "counters": {}, "active_tokens": {}, "emergencies": {}, "doctor_statuses": {},
}
_meta_cache: Dict[str, Any] = {"at": 0.0, "data": None}

class WeeklyOPD(BaseModel):
    model_config = ConfigDict(extra="ignore")
    monday: str = "Closed"; tuesday: str = "Closed"; wednesday: str = "Closed"; thursday: str = "Closed"
    friday: str = "Closed"; saturday: str = "Closed"; sunday: str = "Closed"

class HospitalModel(BaseModel):
    model_config = ConfigDict(extra="ignore")
    city: str; name: str; mobile: str; password: str
    location: str = ""; map_url: str = ""; rghs: bool = False; pmjay: bool = False

class DoctorModel(BaseModel):
    model_config = ConfigDict(extra="ignore")
    hospital_name: str; city: str; name: str; speciality: str = "General Medicine"
    avg_time_per_patient: int = 5; opd_fees: int = 200; is_available: bool = True
    opd_timing: WeeklyOPD = Field(default_factory=WeeklyOPD)

class PatientModel(BaseModel):
    model_config = ConfigDict(extra="ignore")
    city: str; hospital_name: str; doctor_name: str; patient_name: str
    age: Any = "N/A"; gender: str = "N/A"; mobile: str; address: Any = "N/A"; status: str = "Unpaid"

class AuthReceptionModel(BaseModel):
    city: str; hospital_name: str; password: str; doctor_name: str = ""


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)

def today_str() -> str:
    return now_ist().strftime("%Y-%m-%d")

def norm(v: Any) -> str:
    return str(v or "").strip().lower()

def clean(v: Any) -> str:
    return str(v or "").strip()

def is_paid_status(value: Any) -> bool:
    return norm(value) == "paid"

def fix_id(item: Any) -> Any:
    if not isinstance(item, dict): return item
    x = dict(item)
    if "_id" in x:
        x["id"] = str(x["_id"])
        del x["_id"]
    return x

def is_memory_mode() -> bool:
    return mongo_db is None

def verified_filter() -> Dict[str, Any]:
    return {"$or": [{"verified": True}, {"verified": {"$exists": False}}]}

def invalidate_meta():
    _meta_cache["at"] = 0.0; _meta_cache["data"] = None

def date_key(city: str, hosp: str, doc: str, date: Optional[str] = None) -> str:
    return f"{date or today_str()}|{norm(city)}|{norm(hosp)}|{norm(doc)}"

def parse_time_range(value: str) -> Optional[tuple[int, int]]:
    if not value: return None
    s = value.strip().upper().replace("–", "-").replace("—", "-")
    if s in {"CLOSED", "OFF", "HOLIDAY", "NA", "N/A"}: return None
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?\s*-\s*(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?", s)
    if not m: return None
    h1, mi1, ap1, h2, mi2, ap2 = m.groups()
    h1, h2 = int(h1), int(h2); mi1, mi2 = int(mi1 or 0), int(mi2 or 0)
    ap1 = ap1 or ap2 or "AM"; ap2 = ap2 or ap1
    def to_min(h, mi, ap):
        if h == 12: h = 0
        if ap == "PM": h += 12
        return h * 60 + mi
    return to_min(h1, mi1, ap1), to_min(h2, mi2, ap2)

def todays_schedule(doc: Optional[dict]) -> Optional[tuple[int, int]]:
    if not doc: return None
    key = now_ist().strftime("%A").lower()
    return parse_time_range((doc.get("opd_timing") or {}).get(key, "Closed"))

def booking_window_ok(doc: Optional[dict]) -> tuple[bool, str]:
    """Server-side booking gate. Never trust the frontend clock/button state."""
    if not doc:
        return False, "Doctor not found."
    schedule = todays_schedule(doc)
    # Accept legacy schedule formats as well as the current opd_timing map.
    if schedule is None:
        legacy = doc.get("opd_time") or doc.get("opd_hours") or doc.get("timing")
        if isinstance(legacy, str):
            schedule = parse_time_range(legacy)
    if not schedule:
        return False, "Doctor OPD is closed today."
    start_min, end_min = schedule
    cur = now_ist().hour * 60 + now_ist().minute
    if cur < start_min:
        return False, "Today's OPD has not started yet. Token booking is not open."
    if cur >= end_min:
        return False, "Today's OPD time has ended. Token booking is closed."
    return True, ""

def get_mem_hospital(city, name):
    return next((h for h in mem_db["hospitals"] if norm(h.get("city")) == norm(city) and norm(h.get("name")) == norm(name)), None)

def get_mem_doctor(city, hosp, name):
    return next((d for d in mem_db["doctors"] if norm(d.get("city")) == norm(city) and norm(d.get("hospital_name")) == norm(hosp) and norm(d.get("name")) == norm(name)), None)

def mem_visible_hospitals(): return [h for h in mem_db["hospitals"] if h.get("verified", True)]
def mem_visible_doctors(): return [d for d in mem_db["doctors"] if d.get("verified", True)]

def mem_emergency(city,hosp,doc): return bool(mem_db["emergencies"].get(date_key(city,hosp,doc)))
def mem_doctor_available(city,hosp,doc):
    d = get_mem_doctor(city,hosp,doc)
    if d and "is_available" in d: return bool(d["is_available"])
    return bool(mem_db["doctor_statuses"].get(date_key(city,hosp,doc), True))

def require_admin(key: Optional[str], header_key: Optional[str] = None):
    supplied = clean(key or header_key)
    if not supplied or supplied != ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid admin key.")
    return True
    if not key or key.strip() != ADMIN_KEY:
        raise HTTPException(status_code=401, detail="Invalid admin key.")

async def mongo_ping() -> bool:
    if mongo_db is None: return False
    try:
        await mongo_db.command("ping")
        return True
    except Exception as exc:
        print("Mongo ping failed:", exc)
        return False

async def find_one_by_id(collection, item_id: str):
    if ObjectId:
        try:
            x = await collection.find_one({"_id": ObjectId(item_id)})
            if x: return x
        except Exception: pass
    return await collection.find_one({"_id": item_id})

@app.get("/api/health")
@app.get("/health")
async def health():
    mongo_ok = await mongo_ping() if mongo_db is not None else False
    return {"status":"ok", "service":"hospital-token-backend", "time":now_ist().isoformat(), "database":"mongodb" if mongo_ok else ("memory" if is_memory_mode() else "mongodb-unavailable")}

@app.get("/api/meta/bootstrap")
@app.get("/meta/bootstrap")
async def meta_bootstrap():
    import time
    if _meta_cache["data"] is not None and time.time() - _meta_cache["at"] < 15:
        return _meta_cache["data"]
    if mongo_db is not None:
        try:
            vf = verified_filter()
            hs, ds = await asyncio.gather(
                mongo_db.hospitals.find(vf).sort("name", 1).to_list(1000),
                mongo_db.doctors.find(vf).sort("name", 1).to_list(2000),
            )
            # Doctors are patient-visible only when their hospital is verified too.
            visible_hosp_keys = {(norm(h.get("city")), norm(h.get("name"))) for h in hs}
            ds = [d for d in ds if (norm(d.get("city")), norm(d.get("hospital_name"))) in visible_hosp_keys]
            data = {"cities": sorted({clean(h.get("city")).title() for h in hs}), "hospitals":[fix_id(h) for h in hs], "doctors":[fix_id(d) for d in ds]}
            _meta_cache.update(at=time.time(), data=data); return data
        except Exception as exc:
            print("bootstrap mongo error:", exc)
    hs = mem_visible_hospitals(); ds = [d for d in mem_visible_doctors() if get_mem_hospital(d.get("city"), d.get("hospital_name"))]
    data = {"cities": sorted({clean(h.get("city")).title() for h in hs}), "hospitals":[fix_id(h) for h in hs], "doctors":[fix_id(d) for d in ds]}
    _meta_cache.update(at=time.time(), data=data); return data

@app.get("/api/meta/cities")
@app.get("/meta/cities")
async def get_cities(): return (await meta_bootstrap())["cities"]

@app.get("/api/meta/hospitals")
@app.get("/meta/hospitals")
async def get_hospitals(city: str):
    c = norm(city)
    if mongo_db is not None:
        try:
            rows = await mongo_db.hospitals.find({"city":{"$regex":f"^{re.escape(c)}$","$options":"i"}, **verified_filter()}).sort("name",1).to_list(500)
            return [fix_id(x) for x in rows]
        except Exception as exc: print("hospitals error:", exc)
    return [fix_id(h) for h in mem_visible_hospitals() if norm(h.get("city")) == c]

@app.get("/api/meta/doctors")
@app.get("/meta/doctors")
async def get_doctors(city: str, hospital_name: str, include_pending: bool = False):
    c,h = norm(city), norm(hospital_name)
    if mongo_db is not None:
        try:
            q = {"city":{"$regex":f"^{re.escape(c)}$","$options":"i"},"hospital_name":{"$regex":f"^{re.escape(h)}$","$options":"i"}}
            if not include_pending: q.update(verified_filter())
            rows = await mongo_db.doctors.find(q).sort("name",1).to_list(500)
            return [fix_id(x) for x in rows]
        except Exception as exc: print("doctors error:", exc)
    source_docs = mem_db["doctors"] if include_pending else mem_visible_doctors()
    return [fix_id(d) for d in source_docs if norm(d.get("city")) == c and norm(d.get("hospital_name")) == h]

@app.get("/api/hospitals")
@app.get("/hospitals")
async def hospitals_legacy(city: Optional[str]=None): return await get_hospitals(city) if city else (await meta_bootstrap())["hospitals"]

@app.get("/api/doctors")
@app.get("/doctors")
async def doctors_legacy(city: Optional[str]=None, hospital_name: Optional[str]=None):
    if city and hospital_name: return await get_doctors(city,hospital_name)
    return (await meta_bootstrap())["doctors"]

@app.post("/api/hospital/register")
@app.post("/hospital/register")
async def register_hospital(hospital: HospitalModel):
    d = hospital.model_dump(); d["city"] = norm(d["city"]); d["name"] = clean(d["name"]); d["mobile"] = clean(d["mobile"])
    d["rghs"] = bool(d.get("rghs")); d["pmjay"] = bool(d.get("pmjay")); d["schemes"] = {"rghs":d["rghs"],"pmjay":d["pmjay"]}; d["verified"] = False; d["created_at"] = now_ist().isoformat()
    if mongo_db is not None:
        try:
            if await mongo_db.hospitals.find_one({"mobile": d["mobile"]}): raise HTTPException(400,"Mobile already registered!")
            r = await mongo_db.hospitals.insert_one(d); invalidate_meta(); return {"status":"success","id":str(r.inserted_id),"verified":False,"message":"Hospital registered. Waiting for admin verification."}
        except HTTPException: raise
        except Exception as exc: print("register hospital mongo error:",exc); raise HTTPException(503,"Database unavailable. Hospital was not registered.")
    if any(h.get("mobile") == d["mobile"] for h in mem_db["hospitals"]): raise HTTPException(400,"Mobile already registered!")
    d["_id"] = f"hosp_{int(now_ist().timestamp()*1000)}"; mem_db["hospitals"].append(d); invalidate_meta()
    return {"status":"success","id":d["_id"],"verified":False,"message":"Hospital registered. Waiting for admin verification."}

@app.post("/api/doctor/add")
@app.post("/doctor/add")
async def add_doctor(doctor: DoctorModel):
    d = doctor.model_dump(); d["city"] = norm(d["city"]); d["hospital_name"] = clean(d["hospital_name"]); d["name"] = clean(d["name"]); d["verified"] = False; d["created_at"] = now_ist().isoformat()
    if mongo_db is not None:
        try:
            r = await mongo_db.doctors.insert_one(d); invalidate_meta(); return {"status":"success","id":str(r.inserted_id),"verified":False,"message":"Doctor added. Waiting for admin verification."}
        except Exception as exc: print("add doctor mongo error:",exc); raise HTTPException(503,"Database unavailable. Doctor was not added.")
    d["_id"] = f"doc_{int(now_ist().timestamp()*1000)}"; mem_db["doctors"].append(d); invalidate_meta(); return {"status":"success","id":d["_id"],"verified":False,"message":"Doctor added. Waiting for admin verification."}

@app.put("/api/doctor/update/{doctor_id}")
@app.put("/doctor/update/{doctor_id}")
async def update_doctor(doctor_id: str, doctor: DoctorModel):
    d = doctor.model_dump(); d["city"] = norm(d["city"]); d["hospital_name"] = clean(d["hospital_name"]); d["name"] = clean(d["name"])
    if mongo_db is not None:
        try:
            old = await find_one_by_id(mongo_db.doctors, doctor_id)
            if not old: raise HTTPException(404,"Doctor not found")
            d["verified"] = bool(old.get("verified", False))
            await mongo_db.doctors.update_one({"_id":old["_id"]},{"$set":d}); invalidate_meta(); return {"status":"success","message":"Doctor updated successfully!"}
        except HTTPException: raise
        except Exception as exc: print("update doctor mongo error:",exc); raise HTTPException(503,"Database unavailable.")
    for x in mem_db["doctors"]:
        if str(x.get("_id"))==doctor_id or str(x.get("id"))==doctor_id: d["_id"]=x.get("_id"); d["verified"]=x.get("verified",False); x.update(d); invalidate_meta(); return {"status":"success","message":"Doctor updated successfully!"}
    raise HTTPException(404,"Doctor not found")

@app.delete("/api/doctor/delete/{doctor_id}")
@app.delete("/doctor/delete/{doctor_id}")
async def delete_doctor(doctor_id: str):
    if mongo_db is not None:
        try:
            old = await find_one_by_id(mongo_db.doctors, doctor_id)
            if not old: raise HTTPException(404,"Doctor not found")
            await mongo_db.doctors.delete_one({"_id":old["_id"]}); invalidate_meta(); return {"status":"success","message":"Doctor deleted successfully!"}
        except HTTPException: raise
        except Exception as exc: print("delete doctor mongo error:",exc); raise HTTPException(503,"Database unavailable.")
    before=len(mem_db["doctors"]); mem_db["doctors"]=[d for d in mem_db["doctors"] if str(d.get("_id"))!=doctor_id and str(d.get("id"))!=doctor_id]; invalidate_meta()
    if len(mem_db["doctors"])==before: raise HTTPException(404,"Doctor not found")
    return {"status":"success","message":"Doctor deleted successfully!"}

async def get_hospital(city,name):
    if mongo_db is not None:
        try: return await mongo_db.hospitals.find_one({"city":{"$regex":f"^{re.escape(norm(city))}$","$options":"i"},"name":{"$regex":f"^{re.escape(norm(name))}$","$options":"i"}})
        except Exception: pass
    return get_mem_hospital(city,name)

async def get_doctor(city,hosp,name):
    if mongo_db is not None:
        try: return await mongo_db.doctors.find_one({"city":{"$regex":f"^{re.escape(norm(city))}$","$options":"i"},"hospital_name":{"$regex":f"^{re.escape(norm(hosp))}$","$options":"i"},"name":{"$regex":f"^{re.escape(norm(name))}$","$options":"i"}})
        except Exception: pass
    return get_mem_doctor(city,hosp,name)

async def set_emergency(city,hosp,doc,state):
    k=date_key(city,hosp,doc)
    mem_db["emergencies"][k]=state
    if mongo_db is not None: await mongo_db.emergencies.update_one({"id":k},{"$set":{"active":state,"updated_at":now_ist().isoformat()}},upsert=True)

async def is_emergency(city,hosp,doc):
    k=date_key(city,hosp,doc)
    if mongo_db is not None:
        try:
            x=await mongo_db.emergencies.find_one({"id":k}); return bool(x and x.get("active"))
        except Exception: pass
    return bool(mem_db["emergencies"].get(k,False))

async def doctor_available(city,hosp,doc):
    d=await get_doctor(city,hosp,doc)
    return bool(d.get("is_available",True)) if d else True

async def queue_current(city,hosp,doc):
    # The live counter is strictly date-scoped. If an old/stale counter is found,
    # never let it affect today's queue.
    k=date_key(city,hosp,doc)
    current = 0
    if mongo_db is not None:
        try:
            x=await mongo_db.active_tokens.find_one({"id":k})
            current=int(x.get("current",0) or 0) if x else 0
            if current > 0:
                latest=await mongo_db.appointments.find_one({"booking_date":today_str(),"city":{"$regex":f"^{re.escape(norm(city))}$","$options":"i"},"hospital_name":{"$regex":f"^{re.escape(norm(hosp))}$","$options":"i"},"doctor_name":{"$regex":f"^{re.escape(norm(doc))}$","$options":"i"}},sort=[("token_no",-1)])
                if not latest or current > int(latest.get("token_no",0) or 0):
                    current=0
                    await mongo_db.active_tokens.update_one({"id":k},{"$set":{"current":0,"date":today_str()}},upsert=True)
            return current
        except Exception as exc:
            print("queue current mongo error:",exc)
            raise HTTPException(503,"Database unavailable. Please retry.")
    current=int(mem_db["active_tokens"].get(k,0) or 0)
    latest=max([int(a.get("token_no",0) or 0) for a in mem_db["appointments"] if a.get("booking_date")==today_str() and norm(a.get("city"))==norm(city) and norm(a.get("hospital_name"))==norm(hosp) and norm(a.get("doctor_name"))==norm(doc)] or [0])
    if current > latest:
        current=0; mem_db["active_tokens"][k]=0
    return current

async def set_queue_current(city,hosp,doc,n):
    k=date_key(city,hosp,doc); mem_db["active_tokens"][k]=int(n)
    if mongo_db is not None: await mongo_db.active_tokens.update_one({"id":k},{"$set":{"current":int(n),"date":today_str(),"updated_at":now_ist().isoformat()}},upsert=True)

async def today_appointments(city,hosp,doc):
    if mongo_db is not None:
        try:
            q={"city":{"$regex":f"^{re.escape(norm(city))}$","$options":"i"},"hospital_name":{"$regex":f"^{re.escape(norm(hosp))}$","$options":"i"},"doctor_name":{"$regex":f"^{re.escape(norm(doc))}$","$options":"i"},"booking_date":today_str()}
            return await mongo_db.appointments.find(q).sort("token_no",1).to_list(2000)
        except Exception as exc: print("today appointments mongo error:",exc)
    return [a for a in mem_db["appointments"] if a.get("booking_date")==today_str() and norm(a.get("city"))==norm(city) and norm(a.get("hospital_name"))==norm(hosp) and norm(a.get("doctor_name"))==norm(doc)]

async def paid_ahead_count(city,hosp,doc,target_token,current):
    rows=await today_appointments(city,hosp,doc)
    return sum(1 for a in rows if is_paid_status(a.get("status")) and current < int(a.get("token_no",0)) < int(target_token))

@app.post("/api/appointment/book")
@app.post("/appointment/book")
async def book_token(patient: PatientModel):
    p=patient.model_dump(); city,hosp,doc=norm(p["city"]),clean(p["hospital_name"]),clean(p["doctor_name"]); today=today_str()
    d=await get_doctor(city,hosp,doc); h=await get_hospital(city,hosp)
    if not h or not h.get("verified",True): raise HTTPException(400,"Hospital is not verified yet.")
    if not d or not d.get("verified",True): raise HTTPException(400,"Doctor is not verified yet.")
    ok,reason=booking_window_ok(d)
    if not ok: raise HTTPException(400,reason)
    if not await doctor_available(city,hosp,doc): raise HTTPException(400,"Doctor is currently marked unavailable.")
    if await is_emergency(city,hosp,doc):
        # Emergency pauses calling, but token booking remains allowed during OPD hours.
        pass
    mobile=clean(p["mobile"])
    if mongo_db is not None:
        try:
            existing=await mongo_db.appointments.find_one({"mobile":mobile,"city":city,"hospital_name":hosp,"doctor_name":doc,"booking_date":today,"status":{"$ne":"Cancelled"}})
            if existing: raise HTTPException(400,f"A token (#{existing.get('token_no')}) has already been booked today using this mobile number for Dr. {doc}!")
            k=date_key(city,hosp,doc,today)
            counter=await mongo_db.counters.find_one_and_update({"id":k},{"$inc":{"seq":1},"$set":{"date":today}},{"upsert":True,"return_document":ReturnDocument.AFTER})
            token_no=int(counter["seq"])
            p.update({"city":city,"hospital_name":hosp,"doctor_name":doc,"mobile":mobile,"token_no":token_no,"booking_date":today,"created_at":now_ist().isoformat(),"month_year":today[:7],"status":"Paid" if is_paid_status(p.get("status")) else "Unpaid","verified_snapshot":True})
            r=await mongo_db.appointments.insert_one(p); apt_id=str(r.inserted_id)
        except HTTPException: raise
        except Exception as exc: print("book mongo error:",exc); raise HTTPException(503,"Database unavailable. Please retry in a moment.")
    else:
        if any(a.get("mobile")==mobile and a.get("booking_date")==today and norm(a.get("city"))==city and norm(a.get("hospital_name"))==norm(hosp) and norm(a.get("doctor_name"))==norm(doc) and a.get("status")!="Cancelled" for a in mem_db["appointments"]):
            old=next(a for a in mem_db["appointments"] if a.get("mobile")==mobile and a.get("booking_date")==today and norm(a.get("city"))==city and norm(a.get("hospital_name"))==norm(hosp) and norm(a.get("doctor_name"))==norm(doc) and a.get("status")!="Cancelled")
            raise HTTPException(400,f"A token (#{old.get('token_no')}) has already been booked today using this mobile number for Dr. {doc}!")
        k=date_key(city,hosp,doc,today); token_no=int(mem_db["counters"].get(k,0))+1; mem_db["counters"][k]=token_no
        p.update({"city":city,"hospital_name":hosp,"doctor_name":doc,"mobile":mobile,"token_no":token_no,"booking_date":today,"created_at":now_ist().isoformat(),"month_year":today[:7],"status":"Paid" if is_paid_status(p.get("status")) else "Unpaid"}); p["_id"]=f"apt_{int(now_ist().timestamp()*1000)}"; mem_db["appointments"].append(p); apt_id=p["_id"]
    current=await queue_current(city,hosp,doc); ahead=await paid_ahead_count(city,hosp,doc,token_no,current); wait="Doctor in Emergency" if await is_emergency(city,hosp,doc) else ahead*int(d.get("avg_time_per_patient",5))
    return {"status":"success","apt_id":apt_id,"patient_name":p["patient_name"],"age":p.get("age","N/A"),"gender":p.get("gender","N/A"),"mobile":mobile,"address":p.get("address","N/A"),"city":city,"hospital_name":hosp,"hospital_mobile":h.get("mobile","N/A"),"hospital_location":h.get("location","Main Branch"),"map_url":h.get("map_url",""),"rghs":bool(h.get("rghs")),"pmjay":bool(h.get("pmjay")),"doctor_name":doc,"doctor_spec":d.get("speciality","General Medicine"),"speciality":d.get("speciality","General Medicine"),"opd_fees":int(d.get("opd_fees",200)),"token_no":token_no,"live_ongoing":current,"wait_time_mins":wait,"is_emergency":await is_emergency(city,hosp,doc),"doctor_available":await doctor_available(city,hosp,doc),"current_status":p.get("status","Unpaid"),"status":p.get("status","Unpaid"),"booking_date":today}

@app.get("/api/patient/track/{mobile}")
@app.get("/patient/track/{mobile}")
async def track_patient(mobile: str):
    mob=clean(mobile); patient=None
    if mongo_db is not None:
        try: patient=await mongo_db.appointments.find_one({"mobile":mob,"status":{"$ne":"Cancelled"}},sort=[("created_at",-1)])
        except Exception as exc: print("track mongo error:",exc)
    else:
        rows=[a for a in mem_db["appointments"] if a.get("mobile")==mob and a.get("status")!="Cancelled"]; patient=max(rows,key=lambda x:x.get("created_at","") ) if rows else None
    if not patient: raise HTTPException(404,"No active booking found for this mobile number.")
    city,hosp,doc=patient.get("city",""),patient.get("hospital_name",""),patient.get("doctor_name",""); d=await get_doctor(city,hosp,doc); h=await get_hospital(city,hosp); current=await queue_current(city,hosp,doc); ahead=await paid_ahead_count(city,hosp,doc,patient.get("token_no",0),current); wait="Doctor in Emergency" if await is_emergency(city,hosp,doc) else ahead*int((d or {}).get("avg_time_per_patient",5))
    return {**fix_id(patient),"apt_id":fix_id(patient).get("id",fix_id(patient).get("apt_id","")),"hospital_mobile":(h or {}).get("mobile","N/A"),"hospital_location":(h or {}).get("location","Main Branch"),"map_url":(h or {}).get("map_url",""),"rghs":bool((h or {}).get("rghs")),"pmjay":bool((h or {}).get("pmjay")),"doctor_spec":(d or {}).get("speciality","General Medicine"),"speciality":(d or {}).get("speciality","General Medicine"),"opd_fees":int((d or {}).get("opd_fees",200)),"live_ongoing":current,"wait_time_mins":wait,"is_emergency":await is_emergency(city,hosp,doc),"doctor_available":await doctor_available(city,hosp,doc),"current_status":patient.get("status","Unpaid")}

@app.post("/api/appointment/cancel")
@app.post("/appointment/cancel")
async def cancel_token(payload: Dict[str,Any]=Body(...)):
    city,hosp,doc=clean(payload.get("city")),clean(payload.get("hospital_name")),clean(payload.get("doctor_name")); tok=payload.get("token_no"); mob=clean(payload.get("mobile")); today=today_str(); matched=False
    if mongo_db is not None:
        try:
            q={"booking_date":today,"city":{"$regex":f"^{re.escape(norm(city))}$","$options":"i"},"hospital_name":{"$regex":f"^{re.escape(norm(hosp))}$","$options":"i"},"doctor_name":{"$regex":f"^{re.escape(norm(doc))}$","$options":"i"}}
            if mob: q["mobile"]=mob
            if tok is not None: q["token_no"]=int(tok) if str(tok).isdigit() else tok
            r=await mongo_db.appointments.update_one(q,{"$set":{"status":"Cancelled","cancelled_at":now_ist().isoformat()}}); matched=r.matched_count>0
        except Exception as exc: print("cancel mongo error:",exc); raise HTTPException(503,"Database unavailable.")
    else:
        for a in mem_db["appointments"]:
            if a.get("booking_date")==today and (not mob or a.get("mobile")==mob) and (tok is None or str(a.get("token_no"))==str(tok)) and norm(a.get("city"))==norm(city) and norm(a.get("hospital_name"))==norm(hosp) and norm(a.get("doctor_name"))==norm(doc) and a.get("status")!="Cancelled": a["status"]="Cancelled"; a["cancelled_at"]=now_ist().isoformat(); matched=True; break
    if not matched: raise HTTPException(404,"Active token not found or already cancelled.")
    return {"status":"success","message":"Token cancelled successfully! Cancelled tokens are excluded from queue wait-time calculations."}

@app.post("/api/reception/load")
@app.post("/reception/load")
async def reception_load(auth: AuthReceptionModel):
    city,hosp,doc=clean(auth.city),clean(auth.hospital_name),clean(auth.doctor_name); h=await get_hospital(city,hosp)
    if not h: raise HTTPException(404,"Hospital not found.")
    if h.get("password") and h.get("password")!=auth.password: raise HTTPException(401,"Invalid Credentials!")
    rows=await today_appointments(city,hosp,doc); current=await queue_current(city,hosp,doc); d=await get_doctor(city,hosp,doc)
    return {"live_ongoing":current,"is_emergency":await is_emergency(city,hosp,doc),"doctor_available":await doctor_available(city,hosp,doc),"doctor_fees":int((d or {}).get("opd_fees",200)),"tokens":[fix_id(x) for x in rows]}

@app.api_route("/api/reception/action",methods=["GET","POST"])
@app.api_route("/reception/action",methods=["GET","POST"])
async def reception_action(city: Optional[str]=Query(None),hospital_name: Optional[str]=Query(None),doctor_name: Optional[str]=Query(None),action: Optional[str]=Query(None),target_token: Optional[Union[int,str]]=Query(None),body_data: Optional[Dict[str,Any]]=Body(None)):
    b=body_data or {}; city=clean(city or b.get("city")); hosp=clean(hospital_name or b.get("hospital_name")); doc=clean(doctor_name or b.get("doctor_name")); act=clean(action or b.get("action")); tok=target_token if target_token is not None else b.get("target_token")
    if not city or not hosp or not act: raise HTTPException(400,"City, hospital and action are required.")
    if act=="next":
        # Strict queue rule: TODAY + Paid + not Cancelled + token must actually exist.
        # Never increment a counter and never manufacture a token number.
        rows=await today_appointments(city,hosp,doc)
        paid_rows=[]
        for a in rows:
            try: tok_no=int(a.get("token_no",0) or 0)
            except Exception: continue
            if tok_no > 0 and is_paid_status(a.get("status")) and norm(a.get("status")) != "cancelled":
                paid_rows.append((tok_no,a))
        paid_rows.sort(key=lambda z:z[0])
        current=await queue_current(city,hosp,doc)
        # If the stored live number is not a real token from TODAY, discard it.
        today_numbers={int(a.get("token_no",0) or 0) for a in rows if str(a.get("token_no","")).isdigit()}
        if current and current not in today_numbers:
            current=0
            await set_queue_current(city,hosp,doc,0)
        candidates=[item for item in paid_rows if item[0] > current]
        if not candidates:
            return {"status":"success","live_ongoing":current,"message":"No next PAID token is waiting. Queue has not advanced."}
        nxt=candidates[0][0]
        await set_queue_current(city,hosp,doc,nxt)
        await set_emergency(city,hosp,doc,False)
        return {"status":"success","live_ongoing":nxt,"called_token":nxt,"message":f"Token #{nxt} Called!"}
    if act in {"emergency_on","emergency_off","emergency","toggle_emergency"}:
        state=True if act=="emergency_on" else False if act=="emergency_off" else not await is_emergency(city,hosp,doc); await set_emergency(city,hosp,doc,state)
        return {"status":"success","is_emergency":state,"message":"Emergency ON - queue paused." if state else "Emergency OFF - queue resumed."}
    if act in {"set_available","set_unavailable","toggle_doctor_status","toggle_availability"}:
        old=await doctor_available(city,hosp,doc); state=(not old) if act in {"toggle_doctor_status","toggle_availability"} else act=="set_available"
        if mongo_db is not None:
            try:
                r=await mongo_db.doctors.update_one({"city":{"$regex":f"^{re.escape(norm(city))}$","$options":"i"},"hospital_name":{"$regex":f"^{re.escape(norm(hosp))}$","$options":"i"},"name":{"$regex":f"^{re.escape(norm(doc))}$","$options":"i"}},{"$set":{"is_available":state}})
                if not r.matched_count: raise HTTPException(404,"Doctor not found.")
            except HTTPException: raise
            except Exception as exc: raise HTTPException(503,"Database unavailable.")
        else:
            d=get_mem_doctor(city,hosp,doc)
            if not d: raise HTTPException(404,"Doctor not found.")
            d["is_available"]=state
        return {"status":"success","doctor_available":state,"message":f"Doctor status updated to {'Available' if state else 'Not Available'}"}
    if act in {"mark_paid","cancel_token"}:
        if tok is None: raise HTTPException(400,"Target token is required.")
        tok=int(tok) if str(tok).isdigit() else tok; new="Paid" if act=="mark_paid" else "Cancelled"; q={"booking_date":today_str(),"token_no":tok,"city":{"$regex":f"^{re.escape(norm(city))}$","$options":"i"},"hospital_name":{"$regex":f"^{re.escape(norm(hosp))}$","$options":"i"},"doctor_name":{"$regex":f"^{re.escape(norm(doc))}$","$options":"i"}}
        matched=False
        if mongo_db is not None:
            try: matched=(await mongo_db.appointments.update_one(q,{"$set":{"status":new,"updated_at":now_ist().isoformat()}})).matched_count>0
            except Exception as exc: raise HTTPException(503,"Database unavailable.")
        else:
            for a in mem_db["appointments"]:
                if a.get("booking_date")==today_str() and str(a.get("token_no"))==str(tok) and norm(a.get("city"))==norm(city) and norm(a.get("hospital_name"))==norm(hosp) and norm(a.get("doctor_name"))==norm(doc): a["status"]=new; matched=True; break
        if not matched: raise HTTPException(404,f"Today's token #{tok} not found.")
        return {"status":"success","message":f"Token #{tok} {'marked PAID' if new=='Paid' else 'cancelled'} successfully."}
    raise HTTPException(400,f"Unsupported reception action: {act}")

async def ledger_rows(city,hosp,doc,month):
    month=month or now_ist().strftime("%Y-%m")
    if mongo_db is not None:
        try:
            q={"month_year":month}
            if city:q["city"]={"$regex":f"^{re.escape(norm(city))}$","$options":"i"}
            if hosp:q["hospital_name"]={"$regex":re.escape(clean(hosp)),"$options":"i"}
            if doc and norm(doc)!="all":q["doctor_name"]={"$regex":re.escape(clean(doc)),"$options":"i"}
            return await mongo_db.appointments.find(q).sort([("booking_date",1),("token_no",1)]).to_list(5000)
        except Exception as exc: print("ledger mongo error:",exc)
    return [a for a in mem_db["appointments"] if a.get("month_year")==month and (not city or norm(a.get("city"))==norm(city)) and (not hosp or norm(hosp) in norm(a.get("hospital_name"))) and (not doc or norm(doc)=="all" or norm(doc) in norm(a.get("doctor_name")))]

@app.get("/api/reports/ledger/data")
@app.get("/reception/monthly-data")
async def ledger_data(city: Optional[str]="",hospital_name: Optional[str]="",doctor_name: Optional[str]="",month: Optional[str]=""):
    rows=await ledger_rows(city,hospital_name,doctor_name,month); return {"status":"success","target_month":month or now_ist().strftime("%Y-%m"),"summary":{"total":len(rows),"paid":sum(x.get("status")=="Paid" for x in rows),"unpaid":sum(x.get("status")=="Unpaid" for x in rows),"cancelled":sum(x.get("status")=="Cancelled" for x in rows)},"records":[fix_id(x) for x in rows]}

@app.api_route("/api/reception/download-pdf",methods=["GET","POST"])
@app.api_route("/reception/download-pdf",methods=["GET","POST"])
@app.api_route("/api/reports/ledger/pdf",methods=["GET","POST"])
async def ledger_pdf(city: Optional[str]="",hospital_name: Optional[str]="",doctor_name: Optional[str]="",month: Optional[str]=""):
    month=month or now_ist().strftime("%Y-%m"); rows=await ledger_rows(city,hospital_name,doctor_name,month)
    if not HAS_REPORTLAB: raise HTTPException(500,"ReportLab is not installed. Deploy the supplied requirements.txt.")
    buf=io.BytesIO(); doc=SimpleDocTemplate(buf,pagesize=letter,rightMargin=25,leftMargin=25,topMargin=25,bottomMargin=25); styles=getSampleStyleSheet(); story=[]
    title=ParagraphStyle("t",parent=styles["Heading1"],fontSize=16,alignment=1,spaceAfter=8); sub=ParagraphStyle("s",parent=styles["Normal"],fontSize=9,alignment=1,spaceAfter=12)
    story += [Paragraph(xml_escape(f"{clean(hospital_name) or 'Hospital'} - Monthly OPD Ledger"),title),Paragraph(xml_escape(f"City: {clean(city) or 'All'} | Doctor: {clean(doctor_name) or 'All'} | Month: {month}"),sub)]
    paid=sum(x.get("status")=="Paid" for x in rows); unpaid=sum(x.get("status")=="Unpaid" for x in rows); cancelled=sum(x.get("status")=="Cancelled" for x in rows)
    story.append(Paragraph(f"Total Tokens: {len(rows)} | Paid: {paid} | Unpaid: {unpaid} | Cancelled: {cancelled}",styles["Normal"])); story.append(Spacer(1,10))
    data=[["Token","Patient","Doctor","Date","Status","Fee"]]
    for x in rows: data.append([str(x.get("token_no","")),f"{x.get('patient_name','')} / {x.get('mobile','')}",xml_escape(str(x.get("doctor_name",""))),str(x.get("booking_date","")),str(x.get("status","")),f"Rs. {x.get('opd_fees',200)}"])
    table=Table(data,repeatRows=1,colWidths=[45,150,120,70,65,50]); table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#1e3a8a")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),0.4,colors.grey),("FONTSIZE",(0,0),(-1,-1),7),("VALIGN",(0,0),(-1,-1),"TOP")]))
    story.append(table); doc.build(story); buf.seek(0); return StreamingResponse(buf,media_type="application/pdf",headers={"Content-Disposition":f'attachment; filename="Report_{(clean(hospital_name) or "Hospital").replace(" ","_")}_{month}.pdf"',"Cache-Control":"no-store","Content-Length":str(len(buf.getvalue()))})

@app.api_route("/api/patient/download-slip",methods=["GET","POST"])
@app.api_route("/patient/download-slip",methods=["GET","POST"])
async def patient_slip(mobile: Optional[str]="",token_no: Optional[Union[int,str]]=None,city: Optional[str]="",hospital_name: Optional[str]="",doctor_name: Optional[str]="",apt_id: Optional[str]=""):
    patient=None
    if mongo_db is not None:
        try:
            q={};
            if mobile:q["mobile"]=clean(mobile)
            if token_no is not None:q["token_no"]=int(token_no) if str(token_no).isdigit() else token_no
            if city:q["city"]={"$regex":f"^{re.escape(norm(city))}$","$options":"i"}
            if hospital_name:q["hospital_name"]={"$regex":f"^{re.escape(norm(hospital_name))}$","$options":"i"}
            if doctor_name:q["doctor_name"]={"$regex":f"^{re.escape(norm(doctor_name))}$","$options":"i"}
            patient=await mongo_db.appointments.find_one(q,sort=[("created_at",-1)])
        except Exception as exc: print("slip mongo error:",exc)
    else:
        rows=mem_db["appointments"]
        for x in reversed(rows):
            if (not mobile or x.get("mobile")==clean(mobile)) and (token_no is None or str(x.get("token_no"))==str(token_no)) and (not city or norm(x.get("city"))==norm(city)) and (not hospital_name or norm(x.get("hospital_name"))==norm(hospital_name)) and (not doctor_name or norm(x.get("doctor_name"))==norm(doctor_name)): patient=x; break
    if not patient: raise HTTPException(404,"Token not found.")
    if not HAS_REPORTLAB: raise HTTPException(500,"ReportLab is not installed.")
    city=patient.get("city",city); hosp=patient.get("hospital_name",hospital_name); docn=patient.get("doctor_name",doctor_name); h=await get_hospital(city,hosp); d=await get_doctor(city,hosp,docn); current=await queue_current(city,hosp,docn)
    buf=io.BytesIO(); pdf=SimpleDocTemplate(buf,pagesize=letter,rightMargin=36,leftMargin=36,topMargin=36,bottomMargin=36); styles=getSampleStyleSheet(); story=[]
    story += [Paragraph("OFFICIAL OPD PATIENT TOKEN SLIP",styles["Title"]),Spacer(1,10),Paragraph(f"TOKEN #{patient.get('token_no')}",styles["Heading1"]),Spacer(1,10)]
    rows=[["Patient",xml_escape(str(patient.get("patient_name","")))],["Mobile",xml_escape(str(patient.get("mobile","")))],["Hospital",xml_escape(str(hosp))],["City",xml_escape(str(city).title())],["Doctor",xml_escape(str(docn))],["Speciality",xml_escape(str((d or {}).get("speciality","General Medicine")))],["Booking Date",str(patient.get("booking_date",""))],["Current Live",f"#{current}"],["Status",str(patient.get("status","Unpaid"))],["OPD Fee",f"Rs. {(d or {}).get('opd_fees',200)}"]]
    table=Table(rows,colWidths=[120,390]); table.setStyle(TableStyle([("GRID",(0,0),(-1,-1),0.5,colors.grey),("FONTNAME",(0,0),(0,-1),"Helvetica-Bold"),("VALIGN",(0,0),(-1,-1),"TOP"),("FONTSIZE",(0,0),(-1,-1),9),("BACKGROUND",(0,0),(0,-1),colors.HexColor("#eaf0ff"))])); story.append(table); story.append(Spacer(1,15)); story.append(Paragraph("Please keep this slip ready when your paid token is called. Valid for today's OPD only.",styles["Normal"])); pdf.build(story); buf.seek(0)
    return StreamingResponse(buf,media_type="application/pdf",headers={"Content-Disposition":f'attachment; filename="Token_Slip_{patient.get("token_no")}_{patient.get("booking_date",today_str())}.pdf"',"Cache-Control":"no-store","Content-Length":str(len(buf.getvalue()))})

# ---------------- PRIVATE ADMIN ----------------
@app.get("/api/admin/check")
@app.get("/admin/check")
async def admin_check(x_admin_key: Optional[str]=Query(None), admin_key: Optional[str]=Query(None), x_admin_key_header: Optional[str]=Header(None, alias="X-Admin-Key")):
    require_admin(x_admin_key or admin_key, x_admin_key_header)
    return {"status":"ok","message":"Admin key accepted."}

@app.get("/api/admin/pending")
@app.get("/admin/pending")
async def admin_pending(x_admin_key: Optional[str]=Query(None), admin_key: Optional[str]=Query(None), x_admin_key_header: Optional[str]=Header(None, alias="X-Admin-Key")):
    require_admin(x_admin_key or admin_key, x_admin_key_header)
    if mongo_db is not None:
        try:
            hs=await mongo_db.hospitals.find({"verified":False}).sort("created_at",1).to_list(1000); ds=await mongo_db.doctors.find({"verified":False}).sort("created_at",1).to_list(2000)
            return {"hospitals":[fix_id(x) for x in hs],"doctors":[fix_id(x) for x in ds]}
        except Exception as exc: raise HTTPException(503,"Database unavailable.")
    return {"hospitals":[fix_id(x) for x in mem_db["hospitals"] if x.get("verified") is False],"doctors":[fix_id(x) for x in mem_db["doctors"] if x.get("verified") is False]}

async def admin_set_verified(kind:str,item_id:str,verified:bool):
    if mongo_db is not None:
        collection=mongo_db.hospitals if kind=="hospital" else mongo_db.doctors
        old=await find_one_by_id(collection,item_id)
        if not old: raise HTTPException(404,f"{kind.title()} not found")
        await collection.update_one({"_id":old["_id"]},{"$set":{"verified":verified,"verified_at":now_ist().isoformat()}}); invalidate_meta(); return
    arr=mem_db["hospitals" if kind=="hospital" else "doctors"]
    for x in arr:
        if str(x.get("_id"))==item_id or str(x.get("id"))==item_id: x["verified"]=verified; x["verified_at"]=now_ist().isoformat(); invalidate_meta(); return
    raise HTTPException(404,f"{kind.title()} not found")

@app.post("/api/admin/hospital/{item_id}/verify")
@app.post("/admin/hospital/{item_id}/verify")
async def verify_hospital(item_id:str,x_admin_key:Optional[str]=Query(None),admin_key:Optional[str]=Query(None),x_admin_key_header:Optional[str]=Header(None,alias="X-Admin-Key")):
    require_admin(x_admin_key or admin_key, x_admin_key_header); await admin_set_verified("hospital",item_id,True); return {"status":"success","message":"Hospital approved."}

@app.post("/api/admin/doctor/{item_id}/verify")
@app.post("/admin/doctor/{item_id}/verify")
async def verify_doctor(item_id:str,x_admin_key:Optional[str]=Query(None),admin_key:Optional[str]=Query(None),x_admin_key_header:Optional[str]=Header(None,alias="X-Admin-Key")):
    require_admin(x_admin_key or admin_key, x_admin_key_header); await admin_set_verified("doctor",item_id,True); return {"status":"success","message":"Doctor approved."}

@app.post("/api/admin/hospital/{item_id}/reject")
@app.post("/admin/hospital/{item_id}/reject")
async def reject_hospital(item_id:str,x_admin_key:Optional[str]=Query(None),admin_key:Optional[str]=Query(None),x_admin_key_header:Optional[str]=Header(None,alias="X-Admin-Key")):
    require_admin(x_admin_key or admin_key, x_admin_key_header)
    if mongo_db is not None:
        old=await find_one_by_id(mongo_db.hospitals,item_id)
        if not old: raise HTTPException(404,"Hospital not found")
        await mongo_db.hospitals.delete_one({"_id":old["_id"]}); invalidate_meta(); return {"status":"success","message":"Hospital rejected and removed."}
    before=len(mem_db["hospitals"]); mem_db["hospitals"]=[x for x in mem_db["hospitals"] if str(x.get("_id"))!=item_id]; invalidate_meta();
    if len(mem_db["hospitals"])==before: raise HTTPException(404,"Hospital not found")
    return {"status":"success","message":"Hospital rejected and removed."}

@app.post("/api/admin/doctor/{item_id}/reject")
@app.post("/admin/doctor/{item_id}/reject")
async def reject_doctor(item_id:str,x_admin_key:Optional[str]=Query(None),admin_key:Optional[str]=Query(None),x_admin_key_header:Optional[str]=Header(None,alias="X-Admin-Key")):
    require_admin(x_admin_key or admin_key, x_admin_key_header)
    if mongo_db is not None:
        old=await find_one_by_id(mongo_db.doctors,item_id)
        if not old: raise HTTPException(404,"Doctor not found")
        await mongo_db.doctors.delete_one({"_id":old["_id"]}); invalidate_meta(); return {"status":"success","message":"Doctor rejected and removed."}
    before=len(mem_db["doctors"]); mem_db["doctors"]=[x for x in mem_db["doctors"] if str(x.get("_id"))!=item_id]; invalidate_meta();
    if len(mem_db["doctors"])==before: raise HTTPException(404,"Doctor not found")
    return {"status":"success","message":"Doctor rejected and removed."}

# Serve the public patient app and the private admin page. Admin is not linked anywhere.
if os.path.isdir(PUBLIC_DIR):
    app.mount("/public",StaticFiles(directory=PUBLIC_DIR),name="public")

@app.get("/admin.html",response_class=HTMLResponse)
async def admin_page():
    path=os.path.join(APP_DIR,"admin.html")
    if not os.path.exists(path): raise HTTPException(404,"Admin page not deployed")
    return FileResponse(path,media_type="text/html")

@app.get("/admin",response_class=HTMLResponse)
async def admin_alias(): return await admin_page()

@app.get("/",response_class=HTMLResponse)
async def root():
    # Prefer the root index.html so an older public/index.html cannot silently override the fixed frontend.
    path=os.path.join(APP_DIR,"index.html")
    if os.path.exists(path): return FileResponse(path,media_type="text/html")
    path2=os.path.join(PUBLIC_DIR,"index.html")
    if os.path.exists(path2): return FileResponse(path2,media_type="text/html")
    return HTMLResponse("<h1>Hospital Token backend is running.</h1>")

@app.on_event("startup")
async def startup():
    if mongo_db is not None:
        ok=await mongo_ping(); print("MongoDB:","CONNECTED" if ok else "UNAVAILABLE")
        if ok:
            try:
                await mongo_db.appointments.create_index([("booking_date",1),("city",1),("hospital_name",1),("doctor_name",1),("token_no",1)])
                await mongo_db.appointments.create_index([("mobile",1),("booking_date",1)])
                await mongo_db.counters.create_index("id",unique=True)
                await mongo_db.active_tokens.create_index("id",unique=True)
            except Exception as exc: print("Index setup warning:",exc)
    else:
        print("MONGO_URI not configured: running in local memory mode.")

if __name__=="__main__":
    import uvicorn
    uvicorn.run("main:app",host="0.0.0.0",port=int(os.getenv("PORT",3000)))
