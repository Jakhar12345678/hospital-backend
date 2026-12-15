from fastapi import Response
import os
import io
import json
import datetime
import time
from typing import List, Dict, Optional, Any, Union
from fastapi import Request, FastAPI, HTTPException, status, Query, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, FileResponse
from pydantic import BaseModel, Field

# Try Motor for Async MongoDB, PyMongo fallback, or In-memory DB
try:
    from motor.motor_asyncio import AsyncIOMotorClient
    HAS_MOTOR = True
except ImportError:
    HAS_MOTOR = False

try:
    from bson import ObjectId
except ImportError:
    ObjectId = str

# Try ReportLab for PDF generation
try:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    HAS_REPORTLAB = True
except ImportError:
    HAS_REPORTLAB = False

app = FastAPI(title="Hospital Mega App", version="3.0.0")

# Enable CORS for all origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mongo DB Connection Configuration
MONGO_DETAILS = os.environ.get("MONGO_URL") or os.environ.get("MONGODB_URI") or os.environ.get("MONGO_URI")

client = None
db = None

if HAS_MOTOR and MONGO_DETAILS:
    try:
        client = AsyncIOMotorClient(MONGO_DETAILS, serverSelectionTimeoutMS=5000)
        db = client["hospital_master_db"]
    except Exception as e:
        print("AsyncIOMotorClient connection warning:")
else:
    print("MONGO_URL/MONGODB_URI/MONGO_URI is not configured; MongoDB is unavailable.")

# In-Memory Backup Storage
mem_db = {
    "hospitals": [],
    "doctors": [],
    "appointments": [],
    "counters": {},
    "active_tokens": {},
    "emergencies": {},
    "doctor_statuses": {}
}

# Schemas
class WeeklyOPD(BaseModel):
    monday: str = "Closed"
    tuesday: str = "Closed"
    wednesday: str = "Closed"
    thursday: str = "Closed"
    friday: str = "Closed"
    saturday: str = "Closed"
    sunday: str = "Closed"

class HospitalModel(BaseModel):
    business_pan: str = ""
    gst: str = ""
    owner_pan: str = ""
    business_type: str = ""
    postal_code: str = ""
    address_line2: str = Field(default="", max_length=100)
    route_consent: bool = False
    state: str = ""
    linked_account_id: str = ""
    email: str = ""
    contact_name: str = ""
    bank_account: str = ""
    bank_ifsc: str = ""
    bank_holder: str = ""
    city: str
    name: str
    mobile: str
    password: str
    location: Optional[str] = ""
    map_url: Optional[str] = ""

class HospitalUpdateModel(BaseModel):
    email: Optional[str] = None
    contact_name: Optional[str] = None
    bank_account: Optional[str] = None
    bank_ifsc: Optional[str] = None
    bank_holder: Optional[str] = None
    postal_code: Optional[str] = None
    address_line2: Optional[str] = Field(default=None, max_length=100)
    business_pan: Optional[str] = None
    gst: Optional[str] = None
    owner_pan: Optional[str] = None
    business_type: Optional[str] = None
    route_consent: Optional[bool] = None
    state: Optional[str] = None
    linked_account_id: Optional[str] = None
    city: Optional[str] = None
    name: Optional[str] = None
    mobile: Optional[str] = None
    password: Optional[str] = None
    location: Optional[str] = None
    map_url: Optional[str] = None

class DoctorModel(BaseModel):
    doctor_pin: Optional[str] = None
    opd_fees: Optional[int] = Field(default=None, ge=0)
    hospital_name: str
    city: str
    name: str
    speciality: str
    avg_time_per_patient: int = 5
    opd_timing: Optional[WeeklyOPD] = Field(default_factory=WeeklyOPD)

class PatientModel(BaseModel):
    city: str
    hospital_name: str
    doctor_name: str
    patient_name: str
    age: Any = "N/A"
    gender: str = "N/A"
    mobile: str
    address: Any = "N/A"
    status: Optional[str] = "Unpaid"

class AuthReceptionModel(BaseModel):
    city: str
    hospital_name: str
    password: str
    doctor_name: str

def fix_id(item):
    if isinstance(item, dict):
        item_copy = dict(item)
        if "_id" in item_copy:
            item_copy["id"] = str(item_copy["_id"])
            del item_copy["_id"]
        return item_copy
    return item

# --- ENDPOINTS ---

@app.get("/api/health")
async def health():
    await require_db().command("ping")
    return {"status":"ok"}

@app.post("/api/doctor/queue")
async def doctor_queue(request: Request):
    body = await request.json()
    query = {key:exact(str(body.get(key,""))) for key in ("city","hospital_name")}
    doctor = await require_db().doctors.find_one(dict(query,name=exact(str(body.get("doctor_name","")))))
    supplied = request.headers.get("X-Doctor-Pin","")
    if not doctor or not supplied or not hmac.compare_digest(str(doctor.get("doctor_pin","")),supplied):
        raise HTTPException(403,"Invalid doctor credentials")
    query.update(doctor_name=exact(doctor["name"]),booking_date=payment_today(),status="Paid")
    rows = await require_db().appointments.find(query,{"_id":0,"patient_name":1,"token_no":1}).sort("token_no",1).to_list(None)
    return {"tokens":rows}

@app.get("/api/meta/cities")
@app.get("/meta/cities")
async def get_cities(state: Optional[str] = None):
    q = dict(PUBLIC)
    if state: q['state'] = exact(state)
    return sorted({str(c).capitalize() for c in await require_db().hospitals.distinct('city',q) if c})

import re, hmac
PUBLIC = {'approval_status': {'$nin': ['pending','rejected','suspended']}}
def exact(value): return {'$regex': '^'+re.escape(value.strip())+'$', '$options':'i'}
def require_db():
    if db is None: raise HTTPException(503,'MongoDB unavailable')
    return db

def public_hospital(h):
    return {k:v for k,v in fix_id(h).items() if k not in ('password','linked_account_id','security_pin','bank_account','bank_ifsc','bank_holder','owner_pan','business_pan','gst','route_lock','route_inflight','route_until','route_diagnostic','email','contact_name','product_id','stakeholder_id','address_line2')}
def id_query(value):
    try: return {'$or':[{'_id':ObjectId(value)},{'_id':value}]}
    except Exception: return {'_id':value}
async def hospital_auth(request, city, name):
    h=await require_db().hospitals.find_one({'city':exact(city),'name':exact(name)})
    pin=request.headers.get('X-Hospital-Pin','')
    if not h or not pin or not hmac.compare_digest(str(h.get('password','')),pin): raise HTTPException(403,'Invalid hospital security PIN')
    return h
@app.get('/api/meta/states')
async def states():
    return sorted({str(x) for x in await require_db().hospitals.distinct('state',PUBLIC) if x})
@app.get('/api/meta/hospitals')
@app.get('/meta/hospitals')
@app.get('/api/hospitals')
@app.get('/hospitals')
async def get_hospitals(city: Optional[str]=None,state: Optional[str]=None):
    q=dict(PUBLIC)
    if city: q['city']=exact(city)
    if state: q['state']=exact(state)
    return [public_hospital(h) for h in await require_db().hospitals.find(q).to_list(None)]
@app.get('/api/hospital/edit-profile')
async def hospital_edit_profile(city: str, name: str, request: Request):
    h = await hospital_auth(request, city, name)
    return JSONResponse({**{k:h.get(k,'') for k in ('city','name','state','mobile','location','map_url','address_line2')}, 'id':str(h['_id'])}, headers={'Cache-Control':'no-store'})

@app.get('/api/meta/doctors')
@app.get('/meta/doctors')
@app.get('/api/doctors')
@app.get('/doctors')
async def get_doctors(request: Request,city: Optional[str]=None,hospital_name: Optional[str]=None,include_pending:bool=False):
    d=require_db(); q={}
    if city: q['city']=exact(city)
    if hospital_name: q['hospital_name']=exact(hospital_name)
    if include_pending and city and hospital_name: await hospital_auth(request,city,hospital_name)
    else:
        hs=await d.hospitals.find(PUBLIC).to_list(None)
        q['$or']=[{'city':exact(h['city']),'hospital_name':exact(h['name'])} for h in hs] or [{'_id':None}]
    return [fix_id(x) for x in await d.doctors.find(q,{"doctor_pin":0}).to_list(None)]
@app.post('/api/hospital/register')
@app.post('/hospital/register')
async def register_hospital(hospital: HospitalModel):
    d=require_db(); h=hospital.model_dump(); h['city']=h['city'].strip().lower(); h['address_line2']=h['address_line2'].strip()
    if not h['password']: raise HTTPException(400,'Security PIN required')
    from payments import resume_route
    if h.pop("linked_account_id", ""): raise HTTPException(400, "Linked account is managed by Zivo")
    if not h["route_consent"] or not all(h.get(k) for k in ("email","contact_name","business_type","postal_code","location","state","bank_account","bank_ifsc","bank_holder")):
        raise HTTPException(400,"Provide the registered address, business and settlement details and accept Route terms")
    if await d.hospitals.find_one({"$or":[{"mobile":h["mobile"]},{"city":exact(h["city"]),"name":exact(h["name"])}]}):
        raise HTTPException(409,"Hospital already registered")
    from payments import validate_kyc
    validate_kyc(h)
    h["approval_status"] = "pending"
    h["consent_at"] = payment_india_now().isoformat()
    r = await d.hospitals.insert_one(h)
    route = await resume_route(d,r.inserted_id)
    return {"status":"success","id":str(r.inserted_id),"route_status":route}
@app.put('/api/hospital/update/{hospital_id}')
@app.put('/hospital/update/{hospital_id}')
async def update_hospital(hospital_id:str,hospital:HospitalUpdateModel,request:Request):
    d=require_db(); h=await d.hospitals.find_one(id_query(hospital_id))
    if not h: raise HTTPException(404,'Hospital not found')
    await hospital_auth(request,h['city'],h['name']); u=hospital.model_dump(exclude_none=True,exclude_unset=True)
    for k in ('city','name'):
        if k in u and u[k].strip().lower()!=h[k].strip().lower(): raise HTTPException(400,'Identity changes require administrator migration')
        u.pop(k,None)
    if "address_line2" in u:
        u["address_line2"] = u["address_line2"].strip()
        if not u["address_line2"]: u.pop("address_line2")
    if u.pop("linked_account_id",None): raise HTTPException(400,"Linked account is managed by Zivo")
    onboarding = ("email","contact_name","bank_account","bank_ifsc","bank_holder","postal_code","business_type","route_consent")
    enroll = not h.get("bank_submitted") and u.get("route_consent")
    if enroll:
        from payments import validate_kyc
        validate_kyc(u)
        if not all(u.get(k) or h.get(k) for k in onboarding): raise HTTPException(400,"Complete Route onboarding fields")
        u["consent_at"] = payment_india_now().isoformat()
    else:
        for k in (*onboarding,"owner_pan","business_pan","gst"): u.pop(k,None)
    if u: await d.hospitals.update_one({'_id':h['_id']},{'$set':u})
    if enroll:
        from payments import resume_route
        return {'status':'success','route_status':await resume_route(d,h['_id'])}
    return {'status':'success'}
@app.post('/api/doctor/add')
@app.post('/doctor/add')
async def add_doctor(doctor:DoctorModel,request:Request):
    from hashlib import sha256
    from pymongo.errors import DuplicateKeyError

    h = await hospital_auth(request, doctor.city, doctor.hospital_name)
    doctors = require_db().doctors
    name = doctor.name.strip()
    if not name:
        raise HTTPException(400, "Doctor name is required")
    identity = {"city": exact(h["city"]), "hospital_name": exact(h["name"]), "name": exact(name)}
    # Preserve legacy doctor IDs: first check existing name-based queues.
    if await doctors.find_one(identity, {"_id": 1}):
        raise HTTPException(409, "Doctor already exists. Load the doctor list to edit.")
    # MongoDB's built-in unique _id also protects simultaneous retries.
    doctor_id = ObjectId(sha256(f"doctor:{h['_id']}:{name.casefold()}".encode()).hexdigest()[:24])
    x = doctor.model_dump(exclude_none=True)
    x.update(_id=doctor_id, city=h["city"], hospital_name=h["name"], name=name)
    try:
        await doctors.insert_one(x)
    except DuplicateKeyError:
        raise HTTPException(409, "Doctor already exists. Load the doctor list to edit.") from None
    return {"status": "success"}

@app.put('/api/doctor/update/{doctor_id}')
@app.put('/doctor/update/{doctor_id}')
async def update_doctor(doctor_id:str,doctor:DoctorModel,request:Request):
    d=require_db(); old=await d.doctors.find_one(id_query(doctor_id))
    if not old: raise HTTPException(404,'Doctor not found')
    await hospital_auth(request,old['city'],old['hospital_name']); x=doctor.model_dump(exclude_none=True)
    for k in ('city','hospital_name','name'):
        if x[k].strip().lower()!=old[k].strip().lower(): raise HTTPException(400,'Identity changes require administrator migration')
        x.pop(k)
    await d.doctors.update_one({'_id':old['_id']},{'$set':x}); return {'status':'success'}
@app.delete('/api/doctor/delete/{doctor_id}')
@app.delete('/doctor/delete/{doctor_id}')
async def delete_doctor(doctor_id:str,request:Request):
    d=require_db(); old=await d.doctors.find_one(id_query(doctor_id))
    if not old: raise HTTPException(404,'Doctor not found')
    await hospital_auth(request,old['city'],old['hospital_name']); await d.doctors.delete_one({'_id':old['_id']}); return {'status':'success'}
def admin_auth(request):
    key=os.getenv('ZIVO_ADMIN_PASSWORD','')
    if not key or not hmac.compare_digest(key,request.headers.get('X-Admin-Password','')): raise HTTPException(403,'Invalid admin password')
@app.get('/admin.html')
async def admin_page(): return FileResponse(os.path.join(os.path.dirname(__file__),'admin.html'),headers={'Cache-Control':'no-store'})
@app.get('/api/admin/hospitals')
async def admin_list(request:Request):
    from payments import admin_route_diagnostic, route_requires_approval
    admin_auth(request)
    return [dict(public_hospital(h),linked_account_id=h.get('linked_account_id',''),
                 route_diagnostic=admin_route_diagnostic(h),
                 route_can_retry=bool(h.get('route_consent') and not h.get('route_inflight')
                     and (not route_requires_approval() or h.get('approval_status') == 'approved')
                     and (h.get('linked_account_id') or str(h.get('address_line2') or '').strip())
                     and h.get('route_status') != 'provider_reconciliation_required'))
            for h in await require_db().hospitals.find({}).to_list(None)]
@app.post('/api/admin/hospitals/{hospital_id}/{decision}')
async def admin_decide(hospital_id:str,decision:str,request:Request):
    admin_auth(request)
    if decision not in ('approved','rejected','suspended','retry'): raise HTTPException(400,'Invalid decision')
    if decision == 'retry':
        from payments import resume_route, admin_route_diagnostic
        d=require_db(); h=await d.hospitals.find_one(id_query(hospital_id))
        if not h: raise HTTPException(404,'Hospital not found')
        state = await resume_route(d,h['_id'])
        if state == 'processing':
            return {'route_status':state,'route_diagnostic':None}
        saved = await d.hospitals.find_one({'_id':h['_id']})
        return {'route_status':state,'route_diagnostic':admin_route_diagnostic(saved or {})}
    from payments import resume_route, route_requires_approval
    d = require_db()
    r = await d.hospitals.update_one(id_query(hospital_id), {'$set': {'approval_status':decision}})
    if not r.matched_count: raise HTTPException(404,'Hospital not found')
    if decision == 'approved' and route_requires_approval():
        h = await d.hospitals.find_one(id_query(hospital_id))
        if h and h.get('route_consent') and (h.get('linked_account_id') or str(h.get('address_line2') or '').strip()):
            return {'status':'success', 'route_status':await resume_route(d,h['_id'])}
    return {'status':'success'}

# Helper functions for hospital-wide emergency and doctor status synchronization
def check_is_emergency(norm_city: str, clean_hosp: str, clean_doc: str) -> bool:
    if not norm_city and not clean_hosp:
        return False
    exact_key = payment_daily_key(norm_city,clean_hosp,clean_doc)
    hosp_key = f"{norm_city}_{clean_hosp}"
    if mem_db.get("emergencies") and (mem_db["emergencies"].get(exact_key) or mem_db["emergencies"].get(hosp_key)):
        return True
    prefix = f"{norm_city}_{clean_hosp}_"
    for k, v in (mem_db.get("emergencies") or {}).items():
        if k.startswith(prefix) and v:
            return True
    return False

def check_is_doc_available(norm_city: str, clean_hosp: str, clean_doc: str) -> bool:
    if not norm_city and not clean_hosp:
        return True
    exact_key = payment_daily_key(norm_city,clean_hosp,clean_doc)
    hosp_key = f"{norm_city}_{clean_hosp}"
    doc_statuses = mem_db.get("doctor_statuses", {})
    if exact_key in doc_statuses and doc_statuses[exact_key] is not None:
        return bool(doc_statuses[exact_key])
    if hosp_key in doc_statuses and doc_statuses[hosp_key] is not None:
        return bool(doc_statuses[hosp_key])
    prefix = f"{norm_city}_{clean_hosp}_"
    for k, v in doc_statuses.items():
        if k.startswith(prefix) and v is not None:
            return bool(v)
    doc = next((d for d in mem_db["doctors"] if (not norm_city or d.get("city", "").lower() == norm_city) and (not clean_hosp or clean_hosp in d.get("hospital_name", "").lower() or d.get("hospital_name", "").lower() in clean_hosp)), None)
    if doc and doc.get("is_available") is not None:
        return bool(doc.get("is_available"))
    return True

def set_emergency_status(norm_city: str, clean_hosp: str, clean_doc: str, state: bool):
    if "emergencies" not in mem_db:
        mem_db["emergencies"] = {}
    exact_key = payment_daily_key(norm_city,clean_hosp,clean_doc)
    hosp_key = f"{norm_city}_{clean_hosp}"
    mem_db["emergencies"][exact_key] = state
    mem_db["emergencies"][hosp_key] = state
    prefix = f"{norm_city}_{clean_hosp}_"
    for k in list(mem_db["emergencies"].keys()):
        if k.startswith(prefix):
            mem_db["emergencies"][k] = state

def set_doctor_availability_status(norm_city: str, clean_hosp: str, clean_doc: str, state: bool):
    if "doctor_statuses" not in mem_db:
        mem_db["doctor_statuses"] = {}
    exact_key = payment_daily_key(norm_city,clean_hosp,clean_doc)
    hosp_key = f"{norm_city}_{clean_hosp}"
    mem_db["doctor_statuses"][exact_key] = state
    mem_db["doctor_statuses"][hosp_key] = state
    prefix = f"{norm_city}_{clean_hosp}_"
    for k in list(mem_db["doctor_statuses"].keys()):
        if k.startswith(prefix):
            mem_db["doctor_statuses"][k] = state
    docs = [d for d in mem_db["doctors"] if (not norm_city or d.get("city", "").lower() == norm_city) and (not clean_hosp or clean_hosp in d.get("hospital_name", "").lower() or d.get("hospital_name", "").lower() in clean_hosp)]
    if docs:
        for d in docs:
            d["is_available"] = state
    else:
        mem_db["doctors"].append({"id": f"doc_{int(time.time()*1000)}", "city": norm_city, "hospital_name": clean_hosp, "name": clean_doc or "General Doctor", "is_available": state})

async def get_persisted_emergency(city: str, hospital_name: str, doctor_name: str) -> bool:
    if db is not None:
        try:
            key = f"{city}_{hospital_name}_{doctor_name}"
            doc = await db.emergencies.find_one({"id": key})
            if doc is not None:
                return bool(doc.get("active", False))
            hosp_doc = await db.emergencies.find_one({"id": f"{city}_{hospital_name}"})
            if hosp_doc is not None:
                return bool(hosp_doc.get("active", False))
        except Exception as e:
            print("Mongo emergency lookup warning:")
    return check_is_emergency(city, hospital_name, doctor_name)

async def get_persisted_doctor_available(city: str, hospital_name: str, doctor_name: str) -> bool:
    if db is not None:
        try:
            doc = await db.doctors.find_one({
                "city": {"$regex": f"^{city}$", "$options": "i"},
                "hospital_name": {"$regex": f"^{hospital_name}$", "$options": "i"},
                "name": {"$regex": f"^{doctor_name}$", "$options": "i"}
            })
            if doc is not None and "is_available" in doc:
                return bool(doc.get("is_available"))
        except Exception as e:
            print("Mongo doctor availability lookup warning:")
    return check_is_doc_available(city, hospital_name, doctor_name)

@app.post("/api/appointment/book")
@app.post("/appointment/book")
async def book_token(patient: PatientModel, request: Request):
    await hospital_auth(request,patient.city,patient.hospital_name)
    if patient.status not in ('Paid','Unpaid'): raise HTTPException(400,'Choose a counter payment status')
    if not await require_db().hospitals.find_one(dict(PUBLIC,city=exact(patient.city),name=exact(patient.hospital_name))): raise HTTPException(403,"Hospital not approved")
    p_dict = patient.model_dump()
    norm_city = p_dict["city"].lower().strip()
    clean_hosp = p_dict["hospital_name"].lower().strip()
    clean_doc = p_dict["doctor_name"].lower().strip()
    p_dict["city"] = norm_city
    
    now = payment_india_now()
    today_date = now.strftime("%Y-%m-%d")
    p_dict["created_at"] = now.isoformat()
    p_dict["month_year"] = now.strftime("%Y-%m")
    p_dict["booking_date"] = today_date
    key = payment_daily_key(norm_city,p_dict["hospital_name"],p_dict["doctor_name"])

    if db is not None:
        try:
            existing_booking = await db.appointments.find_one({
                "mobile": p_dict["mobile"],
                "city": p_dict["city"],
                "hospital_name": p_dict["hospital_name"],
                "doctor_name": p_dict["doctor_name"],
                "booking_date": today_date
            })
            if existing_booking:
                raise HTTPException(
                    status_code=400, 
                    detail=f"A token (#{existing_booking['token_no']}) has already been booked today using this mobile number for Dr. {p_dict['doctor_name']}!"
                )

            doctor = await db.doctors.find_one({"city": exact(p_dict["city"]), "hospital_name": exact(p_dict["hospital_name"]), "name": exact(p_dict["doctor_name"])})
            if not doctor: raise HTTPException(404,"Doctor not found")
            from payments import check_open
            check_open(doctor,payment_india_now)
            is_emergency = await get_persisted_emergency(norm_city, clean_hosp, clean_doc)
            is_avail = await get_persisted_doctor_available(norm_city, clean_hosp, clean_doc)

            counter = await db.counters.find_one_and_update(
                {"id": key}, {"$inc": {"seq": 1}}, upsert=True, return_document=True
            )
            token_no = counter["seq"]
            p_dict["token_no"] = token_no
            if not p_dict.get("status"):
                p_dict["status"] = "Paid"

            if doctor and doctor.get("opd_fees") is not None:
                p_dict["opd_fees"] = doctor["opd_fees"]
            await db.appointments.insert_one(p_dict)

            active_token_doc = await db.active_tokens.find_one({"id": key})
            current_live = active_token_doc["current"] if active_token_doc else 0

            waiting_count = max(0, token_no - current_live)
            avg_t = int(doctor.get("avg_time_per_patient", 5)) if doctor else 5
            estimated_wait_mins = "Doctor in Emergency" if is_emergency else (waiting_count * avg_t)

            hosp = await db.hospitals.find_one({"city": p_dict["city"], "name": p_dict["hospital_name"]})
            return {
                "status": "success",
                "patient_name": p_dict["patient_name"],
                "hospital_name": p_dict["hospital_name"],
                "doctor_name": p_dict["doctor_name"],
                "hospital_mobile": hosp.get("mobile", "N/A") if hosp else "N/A",
                "token_no": token_no,
                "opd_fees": p_dict.get("opd_fees"),
                "live_ongoing": current_live,
                "wait_time_mins": estimated_wait_mins,
                **await patient_queue_eta(db, p_dict, doctor, payment_india_now(), current_live,
                    emergency=is_emergency, available=is_avail),
                "is_emergency": is_emergency,
                "doctor_available": is_avail
            }
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(503,"Unable to persist counter booking") from None

    # In-memory fallback
    existing_booking = next((a for a in mem_db["appointments"] if a["mobile"] == p_dict["mobile"] and a["city"] == p_dict["city"] and a["hospital_name"] == p_dict["hospital_name"] and a["doctor_name"] == p_dict["doctor_name"] and a["booking_date"] == today_date and a.get("status") != "Cancelled"), None)
    if existing_booking:
        raise HTTPException(
            status_code=400, 
            detail=f"A token (#{existing_booking['token_no']}) has already been booked today using this mobile number for Dr. {p_dict['doctor_name']}!"
        )

    cur_seq = mem_db["counters"].get(key, 0) + 1
    mem_db["counters"][key] = cur_seq
    token_no = cur_seq
    p_dict["token_no"] = token_no
    p_dict["status"] = p_dict.get("status") or "Paid"
    p_dict["_id"] = f"apt_{int(now.timestamp() * 1000)}"
    mem_db["appointments"].append(p_dict)

    current_live = mem_db["active_tokens"].get(key, 0) or mem_db["active_tokens"].get(f"{norm_city}_{clean_hosp}", 0)
    is_emergency = check_is_emergency(norm_city, clean_hosp, clean_doc)
    is_avail = check_is_doc_available(norm_city, clean_hosp, clean_doc)

    doc = next((d for d in mem_db["doctors"] if d.get("city", "").lower() == norm_city and clean_hosp in d.get("hospital_name", "").lower() and clean_doc in d.get("name", "").lower()), None)
    avg_t = int(doc.get("avg_time_per_patient", 5)) if doc else 5
    waiting_count = max(0, token_no - current_live)
    estimated_wait_mins = "Doctor in Emergency" if is_emergency else (waiting_count * avg_t)

    hosp = next((h for h in mem_db["hospitals"] if h.get("city", "").lower() == norm_city and clean_hosp in h.get("name", "").lower()), None)
    return {
        "status": "success",
        "patient_name": p_dict["patient_name"],
        "hospital_name": p_dict["hospital_name"],
        "doctor_name": p_dict["doctor_name"],
        "hospital_mobile": hosp.get("mobile", "N/A") if hosp else "N/A",
        "token_no": token_no,
        "live_ongoing": current_live,
        "wait_time_mins": estimated_wait_mins,
        **patient_eta(doc, payment_india_now(), today_date, token_no, current_live,
            estimated_wait_mins, emergency=is_emergency, available=is_avail, status=p_dict.get("status")),
        "is_emergency": is_emergency,
        "doctor_available": is_avail
    }

def booking_access_required():
    return HTTPException(403, "Use the device you booked on or ask reception for your slip.")

async def checkout_booking(request, mobile=None):
    import time
    reference = request.headers.get("X-Zivo-Checkout", "")
    if db is None or not re.fullmatch(r"[0-9a-f]{32}", reference):
        raise booking_access_required()
    now = int(time.time())
    intent = await db.payment_intents.find_one({
        "_id": reference, "state": "confirmed",
        "$or": [
            {"detail_expires": {"$gt": now}},
            {"detail_expires": {"$exists": False}, "recovery_expires": {"$gt": now}},
        ],
    }, {"payment_id": 1})
    if not intent or not isinstance(intent.get("payment_id"), str):
        raise booking_access_required()
    query = {"payment_id": intent["payment_id"]}
    if mobile is not None:
        query["mobile"] = mobile
    patient = await db.appointments.find_one(query)
    if not patient:
        raise booking_access_required()
    return patient

async def authorized_booking(request, *, appointment_id="", mobile="", token_no=None, city="", hospital=""):
    if request.headers.get("X-Hospital-Pin", ""):
        if not city or not hospital:
            raise booking_access_required()
        h = await hospital_auth(request, city, hospital)
        query = {"city": exact(h["city"]), "hospital_name": exact(h["name"])}
        if appointment_id:
            query.update(id_query(appointment_id))
        elif mobile and token_no is not None:
            query.update(mobile=mobile, token_no=token_no)
        else:
            raise booking_access_required()
        patient = await require_db().appointments.find_one(query)
        if not patient:
            raise booking_access_required()
        return patient
    patient = await checkout_booking(request, mobile or None)
    if appointment_id and appointment_id not in (str(patient.get("_id")), str(patient.get("id"))):
        raise booking_access_required()
    if token_no is not None and token_no != patient.get("token_no"):
        raise booking_access_required()
    return patient

class PatientTrackRequest(BaseModel):
    mobile: str

@app.post("/api/patient/track")
async def track_patient_private(payload: PatientTrackRequest, request: Request, response: Response):
    return await track_patient(payload.mobile, request, response)

@app.get("/api/patient/track/{mobile}")
@app.get("/patient/track/{mobile}")
async def track_patient(mobile: str, request: Request, response: Response):
    clean_mob = mobile.strip()
    patient = await checkout_booking(request, clean_mob)
    response.headers["Cache-Control"] = "no-store"
    if db is not None:
        try:
            if patient:
                norm_city = patient.get("city", "").lower().strip()
                clean_hosp = patient.get("hospital_name", "").lower().strip()
                clean_doc = patient.get("doctor_name", "").lower().strip()

                is_emergency = await get_persisted_emergency(norm_city, clean_hosp, clean_doc)
                is_avail = await get_persisted_doctor_available(norm_city, clean_hosp, clean_doc)

                doctor = await db.doctors.find_one({"city": patient["city"], "hospital_name": patient["hospital_name"], "name": patient["doctor_name"]})
                key = payment_daily_key(norm_city,clean_hosp,clean_doc,patient.get("booking_date"))
                active_token_doc = await db.active_tokens.find_one({"id": key})
                current_live = active_token_doc["current"] if active_token_doc else 0

                waiting_count = max(0, patient["token_no"] - current_live)
                avg_t = int(doctor.get("avg_time_per_patient", 5)) if doctor else 5
                estimated_wait_mins = "Doctor in Emergency" if is_emergency else (waiting_count * avg_t)

                hosp = await db.hospitals.find_one({"city": patient["city"], "name": patient["hospital_name"]})
                return {
                    "status": "success",
                    "apt_id": str(patient.get("_id") or patient.get("id")),
                    "mobile": patient.get("mobile", clean_mob),
                    "patient_name": patient.get("patient_name", "N/A"),
                    "age": patient.get("age", "N/A"),
                    "gender": patient.get("gender", "N/A"),
                    "address": patient.get("address", "N/A"),
                    "hospital_name": patient.get("hospital_name", "Hospital"),
                    "hospital_location": hosp.get("location", "Main Branch") if hosp else "Main Branch",
                    "doctor_name": patient.get("doctor_name", "General Doctor"),
                    "doctor_spec": doctor.get("speciality", "General Medicine") if doctor else "General Medicine",
                    "doctor_available": is_avail,
                    "is_emergency": is_emergency,
                    "hospital_mobile": hosp.get("mobile", "N/A") if hosp else "N/A",
                    "opd_fees": patient.get("opd_fees"),
                    "token_no": patient.get("token_no", 1),
                    "live_ongoing": current_live,
                    "wait_time_mins": estimated_wait_mins,
                    **await patient_queue_eta(db, patient, doctor, payment_india_now(), current_live,
                        emergency=is_emergency, available=is_avail, active=active_token_doc),
                    "current_status": "🚨 EMERGENCY" if is_emergency else patient.get("status", "Unpaid")
                }
        except Exception as e:
            print("Mongo error track_patient:")

    raise HTTPException(503, "Booking details temporarily unavailable")

class CancelAppointmentModel(BaseModel):
    id: Optional[str] = None
    token_no: Optional[Union[int, str]] = None
    mobile: Optional[str] = None
    city: Optional[str] = None
    hospital_name: Optional[str] = None
    doctor_name: Optional[str] = None

@app.post("/api/appointment/cancel")
@app.post("/appointment/cancel")
async def cancel_appointment(payload: CancelAppointmentModel, request: Request):
    value = payload.token_no
    token = int(value) if value is not None and str(value).isdigit() else None
    patient = await authorized_booking(
        request, appointment_id=payload.id or "", mobile=(payload.mobile or "").strip(),
        token_no=token, city=payload.city or "", hospital=payload.hospital_name or "",
    )
    if patient.get("status") == "Paid" and not request.headers.get("X-Hospital-Pin", ""):
        raise HTTPException(409, "Contact reception to cancel a paid booking and ask about a refund.")
    result = await require_db().appointments.update_one(
        {"_id": patient["_id"], "status": patient.get("status")}, {"$set": {"status": "Cancelled"}}
    )
    if not result.matched_count:
        raise HTTPException(409, "Booking changed. Reload and try again.")
    return {"status": "success", "message": "Token cancelled. No refund was issued by this action."}

@app.post("/api/reception/load")
@app.post("/reception/load")
async def load_reception(auth: AuthReceptionModel):
    clean_city = auth.city.lower().strip()
    clean_hosp = auth.hospital_name.strip()
    clean_doc = auth.doctor_name.strip()
    clean_hosp_l = clean_hosp.lower()
    clean_doc_l = clean_doc.lower()

    if db is not None:
        try:
            hosp = await db.hospitals.find_one({"city": exact(clean_city), "name": exact(clean_hosp)})
            if not hosp or not auth.password or not hmac.compare_digest(str(hosp.get("password","")),auth.password):
                raise HTTPException(status_code=401, detail="Invalid Credentials!")

            tokens = await db.appointments.find({"city": exact(clean_city), "hospital_name": exact(clean_hosp), "doctor_name": exact(clean_doc),"booking_date":payment_today()}).to_list(500)
            key = payment_daily_key(clean_city,clean_hosp,clean_doc)
            active_token_doc = await db.active_tokens.find_one({"id": key})
            current_live = active_token_doc["current"] if active_token_doc else 0

            emergency_doc = await db.emergencies.find_one({"id": key})
            hospital_emergency_doc = await db.emergencies.find_one({"id": f"{clean_city}_{clean_hosp_l}"})
            is_emergency = bool((emergency_doc or hospital_emergency_doc or {}).get("active", False))

            doctor = await db.doctors.find_one({"city": exact(clean_city), "hospital_name": exact(clean_hosp), "name": exact(clean_doc)})
            is_avail = bool(doctor.get("is_available", True)) if doctor else check_is_doc_available(clean_city, clean_hosp_l, clean_doc_l)
            doc_fees = doctor.get("opd_fees") if doctor else None

            return {
                "live_ongoing": current_live,
                "is_emergency": is_emergency,
                "doctor_available": is_avail,
                "doctor_fees": doc_fees,
                "tokens": [fix_id(t) for t in tokens]
            }
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(503,"Reception unavailable") from None

    # In-memory fallback
    tokens = [fix_id(a) for a in mem_db["appointments"] if a["city"] == clean_city and clean_hosp_l in a["hospital_name"].lower() and clean_doc_l in a["doctor_name"].lower()]
    key = payment_daily_key(clean_city,clean_hosp,clean_doc)
    current_live = mem_db["active_tokens"].get(key, 0) or mem_db["active_tokens"].get(f"{clean_city}_{clean_hosp_l}", 0)
    
    is_emergency = check_is_emergency(clean_city, clean_hosp_l, clean_doc_l)
    is_avail = check_is_doc_available(clean_city, clean_hosp_l, clean_doc_l)

    doc = next((d for d in mem_db["doctors"] if d["city"] == clean_city and clean_hosp_l in d["hospital_name"].lower() and clean_doc_l in d["name"].lower()), None)
    doc_fees = doc.get("opd_fees") if doc else None

    return {
        "live_ongoing": current_live,
        "is_emergency": is_emergency,
        "doctor_available": is_avail,
        "doctor_fees": doc_fees,
        "tokens": tokens
    }

@app.api_route("/api/reception/action", methods=["GET", "POST"])
@app.api_route("/reception/action", methods=["GET", "POST"])
async def reception_action(
    request: Request,
    city: Optional[str] = Query(None), 
    hospital_name: Optional[str] = Query(None), 
    doctor_name: Optional[str] = Query(None), 
    action: Optional[str] = Query(None), 
    target_token: Optional[Union[int, str]] = Query(None),
    body_data: Optional[Dict[str, Any]] = Body(None)
):
    b = body_data or {}
    city_val = city or b.get("city", "")
    hosp_val = hospital_name or b.get("hospital_name", "")
    doc_val = doctor_name or b.get("doctor_name", "")
    await hospital_auth(request,city_val,hosp_val)
    act_val = action or b.get("action", "")
    token_val = target_token if target_token is not None else b.get("target_token")

    clean_city = city_val.lower().strip()
    clean_hosp = hosp_val.strip()
    clean_doc = doc_val.strip()
    clean_hosp_l = clean_hosp.lower()
    clean_doc_l = clean_doc.lower()
    key = payment_daily_key(clean_city,clean_hosp_l,clean_doc_l)

    if db is not None:
        try:
            if act_val == "next":
                set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, False)
                await db.emergencies.update_one({"id": key}, {"$set": {"active": False}}, upsert=True)
                active_token_doc = await db.active_tokens.find_one({"id": key})
                start_search = (active_token_doc["current"] + 1) if active_token_doc else 1

                next_paid = await db.appointments.find_one({
                    "city": exact(clean_city),
                    "hospital_name": exact(clean_hosp_l),
                    "doctor_name": exact(clean_doc_l),
                    "token_no": {"$gte": start_search},
                    "status": "Paid", "booking_date":payment_today()
                }, sort=[("token_no", 1)])

                if not next_paid:
                    return {"status":"success","live_ongoing":start_search-1,"message":"No more paid tokens today"}
                next_num = next_paid["token_no"]
                await db.active_tokens.update_one({"id": key}, {"$set": {
                    "current": next_num, "called_at": payment_india_now().isoformat()
                }}, upsert=True)
                mem_db["active_tokens"][key] = next_num
                mem_db["active_tokens"][f"{clean_city}_{clean_hosp_l}"] = next_num
                return {"status": "success", "live_ongoing": next_num, "message": f"Token #{next_num} Called!"}

            elif act_val in ["emergency", "toggle_emergency"]:
                curr_state = check_is_emergency(clean_city, clean_hosp_l, clean_doc_l)
                next_state = not curr_state
                set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, next_state)
                await db.emergencies.update_one({"id": key}, {"$set": {"active": next_state}}, upsert=True)
                await db.emergencies.update_one({"id": f"{clean_city}_{clean_hosp_l}"}, {"$set": {"active": next_state}}, upsert=True)
                return {"status": "success", "is_emergency": next_state, "message": "🚨 Emergency Declared! Grid frozen." if next_state else "✅ Emergency Cleared!"}

            elif act_val == "emergency_on":
                set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, True)
                await db.emergencies.update_one({"id": key}, {"$set": {"active": True}}, upsert=True)
                await db.emergencies.update_one({"id": f"{clean_city}_{clean_hosp_l}"}, {"$set": {"active": True}}, upsert=True)
                return {"status": "success", "is_emergency": True, "message": "🚨 Emergency Declared! Grid frozen."}

            elif act_val == "emergency_off":
                set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, False)
                await db.emergencies.update_one({"id": key}, {"$set": {"active": False}}, upsert=True)
                await db.emergencies.update_one({"id": f"{clean_city}_{clean_hosp_l}"}, {"$set": {"active": False}}, upsert=True)
                return {"status": "success", "is_emergency": False, "message": "✅ Emergency Cleared!"}

            elif act_val in ["toggle_doctor_status", "toggle_availability"]:
                curr_a = check_is_doc_available(clean_city, clean_hosp_l, clean_doc_l)
                next_a = not curr_a
                set_doctor_availability_status(clean_city, clean_hosp_l, clean_doc_l, next_a)
                await db.doctors.update_many(
                    {"city": exact(clean_city), "hospital_name": exact(clean_hosp_l), "name":exact(clean_doc_l)},
                    {"$set": {"is_available": next_a}}
                )
                return {"status": "success", "doctor_available": next_a, "message": f"Doctor status updated to {'Available 🟢' if next_a else 'Not Available 🔴'}"}

            elif act_val == "set_available":
                set_doctor_availability_status(clean_city, clean_hosp_l, clean_doc_l, True)
                await db.doctors.update_many(
                    {"city": exact(clean_city), "hospital_name": exact(clean_hosp_l), "name":exact(clean_doc_l)},
                    {"$set": {"is_available": True}}
                )
                return {"status": "success", "doctor_available": True, "message": "Doctor status updated to Available 🟢"}

            elif act_val == "set_unavailable":
                set_doctor_availability_status(clean_city, clean_hosp_l, clean_doc_l, False)
                await db.doctors.update_many(
                    {"city": exact(clean_city), "hospital_name": exact(clean_hosp_l), "name":exact(clean_doc_l)},
                    {"$set": {"is_available": False}}
                )
                return {"status": "success", "doctor_available": False, "message": "Doctor status updated to Not Available 🔴"}

            elif act_val == "mark_paid" and token_val is not None:
                tok_num = int(token_val) if str(token_val).isdigit() else token_val
                await db.appointments.update_many(
                    {
                        "city": exact(clean_city),
                        "hospital_name": exact(clean_hosp_l),
                        "doctor_name": exact(clean_doc_l),
                        "booking_date":payment_today(),
                        "$or": [{"token_no": tok_num}, {"token_no": str(token_val)}, {"_id": token_val}, {"id": token_val}]
                    },
                    {"$set": {"status": "Paid"}}
                )
                for a in mem_db["appointments"]:
                    if str(a.get("token_no")) == str(token_val) or str(a.get("id")) == str(token_val) or str(a.get("_id")) == str(token_val):
                        a["status"] = "Paid"
                return {"status": "success", "message": f"Token #{token_val} Status changed to PAID!"}

            elif act_val == "cancel_token" and token_val is not None:
                tok_num = int(token_val) if str(token_val).isdigit() else token_val
                await db.appointments.update_many(
                    {
                        "city": exact(clean_city),
                        "hospital_name": exact(clean_hosp_l),
                        "doctor_name": exact(clean_doc_l),
                        "booking_date":payment_today(),
                        "$or": [{"token_no": tok_num}, {"token_no": str(token_val)}, {"_id": token_val}, {"id": token_val}]
                    },
                    {"$set": {"status": "Cancelled"}}
                )
                for a in mem_db["appointments"]:
                    if str(a.get("token_no")) == str(token_val) or str(a.get("id")) == str(token_val) or str(a.get("_id")) == str(token_val):
                        a["status"] = "Cancelled"
                return {"status": "success", "message": f"Token #{token_val} Cancelled!"}
        except Exception as e:
            raise HTTPException(503,"Queue action unavailable") from None

    # In-memory fallback
    if act_val == "next":
        set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, False)
        cur_live = mem_db["active_tokens"].get(key, 0) or mem_db["active_tokens"].get(f"{clean_city}_{clean_hosp_l}", 0)
        candidates = [
            a for a in mem_db["appointments"]
            if a.get("city", "").lower() == clean_city
            and clean_hosp_l in a.get("hospital_name", "").lower()
            and clean_doc_l in a.get("doctor_name", "").lower()
            and str(a.get("status", "")).lower() != "cancelled"
            and isinstance(a.get("token_no"), (int, float))
            and int(a.get("token_no")) > int(cur_live)
        ]
        if not candidates:
            return {"status": "success", "live_ongoing": cur_live, "message": "No waiting token found."}
        next_live = min(int(a["token_no"]) for a in candidates)
        mem_db["active_tokens"][key] = next_live
        mem_db["active_tokens"][f"{clean_city}_{clean_hosp_l}"] = next_live
        return {"status": "success", "live_ongoing": next_live, "message": f"Token #{next_live} Called!"}
    elif act_val in ["emergency", "toggle_emergency"]:
        curr = check_is_emergency(clean_city, clean_hosp_l, clean_doc_l)
        next_state = not curr
        set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, next_state)
        return {"status": "success", "is_emergency": next_state, "message": "🚨 Emergency Declared! Grid frozen." if next_state else "✅ Emergency Cleared!"}
    elif act_val == "emergency_on":
        set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, True)
        return {"status": "success", "is_emergency": True, "message": "🚨 Emergency Declared! Grid frozen."}
    elif act_val == "emergency_off":
        set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, False)
        return {"status": "success", "is_emergency": False, "message": "✅ Emergency Cleared!"}
    elif act_val in ["toggle_doctor_status", "toggle_availability"]:
        curr = check_is_doc_available(clean_city, clean_hosp_l, clean_doc_l)
        next_a = not curr
        set_doctor_availability_status(clean_city, clean_hosp_l, clean_doc_l, next_a)
        return {"status": "success", "doctor_available": next_a, "message": f"Doctor status updated to {'Available 🟢' if next_a else 'Not Available 🔴'}"}
    elif act_val == "set_available":
        set_doctor_availability_status(clean_city, clean_hosp_l, clean_doc_l, True)
        return {"status": "success", "doctor_available": True, "message": "Doctor status updated to Available 🟢"}
    elif act_val == "set_unavailable":
        set_doctor_availability_status(clean_city, clean_hosp_l, clean_doc_l, False)
        return {"status": "success", "doctor_available": False, "message": "Doctor status updated to Not Available 🔴"}
    elif act_val == "mark_paid" and token_val is not None:
        for a in mem_db["appointments"]:
            if str(a.get("token_no")) == str(token_val) or str(a.get("id")) == str(token_val) or str(a.get("_id")) == str(token_val):
                a["status"] = "Paid"
        return {"status": "success", "message": f"Token #{token_val} Status changed to PAID!"}
    elif act_val == "cancel_token" and token_val is not None:
        for a in mem_db["appointments"]:
            if str(a.get("token_no")) == str(token_val) or str(a.get("id")) == str(token_val) or str(a.get("_id")) == str(token_val):
                a["status"] = "Cancelled"
        return {"status": "success", "message": f"Token #{token_val} Cancelled!"}

    return {"status": "success", "message": "Action completed."}

async def get_monthly_ledger_data(city: str, hospital_name: str, doctor_name: str, month: str):
    clean_city = (city or "").lower().strip()
    clean_hosp = (hospital_name or "").strip()
    clean_doc = (doctor_name or "").strip()
    clean_hosp_l = clean_hosp.lower()
    clean_doc_l = clean_doc.lower()
    target_month = (month or "").strip() or payment_india_now().strftime("%Y-%m")

    patients = []
    if db is not None:
        try:
            query = {}
            if clean_city:
                query["city"] = exact(clean_city)
            if clean_hosp_l:
                query["hospital_name"] = exact(clean_hosp_l)
            if clean_doc_l and clean_doc_l != "all":
                query["doctor_name"] = exact(clean_doc_l)
            
            if target_month:
                query["$or"] = [
                    {"month_year": target_month},
                    {"booking_date": {"$regex": f"^{target_month}"}},
                    {"created_at": {"$regex": f"^{target_month}"}}
                ]
            patients = await db.appointments.find(query).sort("token_no", 1).to_list(None)
        except Exception as e:
            raise HTTPException(503,"Report unavailable") from None

    if not patients:
        patients = [
            a for a in mem_db["appointments"]
            if (not clean_city or clean_city in a.get("city", "").lower())
            and (not clean_hosp_l or clean_hosp_l in a.get("hospital_name", "").lower() or a.get("hospital_name", "").lower() in clean_hosp_l)
            and (not clean_doc_l or clean_doc_l == "all" or clean_doc_l in a.get("doctor_name", "").lower() or "general" in a.get("doctor_name", "").lower())
            and (a.get("booking_date", "").startswith(target_month) or a.get("created_at", "").startswith(target_month) or a.get("month_year") == target_month)
        ]

    # Never generate fake/sample patient records. Return only real database records.
    return patients

def fee_label(patient):
    amount = patient.get("opd_fees")
    return "Not recorded" if amount is None else f"INR {amount}"

def fee_summary(patients):
    from decimal import Decimal, InvalidOperation
    total = Decimal(0)
    missing = 0
    for row in patients:
        if row.get("status") != "Paid":
            continue
        try:
            fee = Decimal(str(row.get("opd_fees")))
            if not fee.is_finite() or fee < 0:
                raise ValueError
            total += fee
        except (ValueError, InvalidOperation):
            missing += 1
    return {"recorded_paid_fees": float(total), "paid_fees_missing": missing}

@app.get("/api/reports/ledger/data")
@app.get("/reception/monthly-data")
async def get_monthly_ledger_json(
    request: Request,
    city: Optional[str] = Query(""), 
    hospital_name: Optional[str] = Query(""), 
    doctor_name: Optional[str] = Query(""), 
    month: Optional[str] = Query("")
):
    await hospital_auth(request,city,hospital_name)
    target_month = (month or "").strip() or payment_india_now().strftime("%Y-%m")
    patients = await get_monthly_ledger_data(city, hospital_name, doctor_name, target_month)
    total_count = len(patients)
    paid_count = sum(1 for p in patients if p.get("status") == "Paid")
    unpaid_count = sum(1 for p in patients if p.get("status") == "Unpaid")
    cancelled_count = sum(1 for p in patients if p.get("status") == "Cancelled")
    
    return {
        "status": "success",
        "target_month": target_month,
        "city": city or "Jaipur",
        "hospital_name": hospital_name or "SMS Hospital",
        "doctor_name": doctor_name or "All",
        "summary": {
            "total": total_count,
            "paid": paid_count,
            "unpaid": unpaid_count,
            **fee_summary(patients),
            "cancelled": cancelled_count
        },
        "records": [fix_id(p) for p in patients]
    }

@app.api_route("/api/reception/download-pdf", methods=["GET", "POST"])
@app.api_route("/reception/download-pdf", methods=["GET", "POST"])
@app.api_route("/api/reports/ledger/pdf", methods=["GET", "POST"])
async def download_monthly_pdf(
    request: Request,
    city: Optional[str] = Query(""), 
    hospital_name: Optional[str] = Query(""), 
    doctor_name: Optional[str] = Query(""), 
    month: Optional[str] = Query("")
):
    await hospital_auth(request,city,hospital_name)
    target_month = (month or "").strip() or payment_india_now().strftime("%Y-%m")
    patients = await get_monthly_ledger_data(city, hospital_name, doctor_name, target_month)

    total_count = len(patients)
    paid_count = sum(1 for p in patients if p.get("status") == "Paid")
    unpaid_count = sum(1 for p in patients if p.get("status") == "Unpaid")
    cancelled_count = sum(1 for p in patients if p.get("status") == "Cancelled")

    if HAS_REPORTLAB:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=25, leftMargin=25, topMargin=25, bottomMargin=25)
        story = []

        styles = getSampleStyleSheet()
        header_title = ParagraphStyle('ReportTitle', parent=styles['Heading1'], fontSize=16, textColor=colors.HexColor('#1e3a8a'), leading=20, alignment=1)
        sub_title = ParagraphStyle('ReportSub', parent=styles['Normal'], fontSize=9, textColor=colors.HexColor('#475569'), leading=12, alignment=1)
        summary_style = ParagraphStyle('ReportSummary', parent=styles['Normal'], fontSize=9, textColor=colors.HexColor('#0f172a'), leading=14)

        story.append(Paragraph(f"<b>🏥 {hospital_name or 'HOSPITAL'} — PATIENT APPOINTMENT LEDGER</b>", header_title))
        story.append(Paragraph(f"Branch City: <b>{(city or 'All').upper()}</b> | Doctor: <b>{doctor_name or 'All'}</b> | Target Month: <b>{target_month}</b>", sub_title))
        story.append(Spacer(1, 10))

        summary_text = f"<b>Total Tokens:</b> {total_count} &nbsp;&nbsp;|&nbsp;&nbsp; <b>Paid:</b> <font color='#16a34a'>{paid_count}</font> &nbsp;&nbsp;|&nbsp;&nbsp; <b>Unpaid:</b> <font color='#ca8a04'>{unpaid_count}</font> &nbsp;&nbsp;|&nbsp;&nbsp; <b>Cancelled:</b> <font color='#dc2626'>{cancelled_count}</font>"
        fees = fee_summary(patients)
        summary_text += f"<br/>Recorded paid fees: INR {fees['recorded_paid_fees']:.2f} | Paid fees missing: {fees['paid_fees_missing']}"
        story.append(Paragraph(summary_text, summary_style))
        story.append(Spacer(1, 10))

        headers = ["Token", "Patient Details", "Doctor / Dept", "Booking Time", "Status", "Fee"]
        table_data = [headers]

        if not patients:
            table_data.append(["-", "No Patients Found For Selected Query", "-", "-", "-", "-"])
        else:
            for p in patients:
                tok_str = f"#{p.get('token_no', 'N/A')}"
                p_name = p.get('patient_name', 'N/A')
                p_info = f"{p_name}\n({p.get('age', 'N/A')}y/{p.get('gender', 'N/A')}, Mob: {p.get('mobile', 'N/A')})"
                doc_info = f"{p.get('doctor_name', 'General Doctor')}"
                b_time = p.get('booking_date', '') or p.get('created_at', 'N/A')[:10]
                status_str = p.get('status', 'Unpaid')
                if status_str == "Cancelled":
                    status_str += " ❌"
                elif status_str == "Paid":
                    status_str += " ✅"

                table_data.append([
                    tok_str,
                    p_info,
                    doc_info,
                    b_time,
                    status_str,
                    fee_label(p)
                ])

        t = Table(table_data, colWidths=[50, 180, 130, 80, 70, 50])
        t.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#1e3a8a')),
            ('TEXTCOLOR', (0,0), (-1,0), colors.whitesmoke),
            ('ALIGN', (0,0), (-1,-1), 'LEFT'),
            ('FONTNAME', (0,0), (-1,0), 'Helvetica-Bold'),
            ('FONTSIZE', (0,0), (-1,0), 9),
            ('BOTTOMPADDING', (0,0), (-1,0), 6),
            ('TOPPADDING', (0,0), (-1,0), 6),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cbd5e1')),
            ('FONTSIZE', (0,1), (-1,-1), 8),
            ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
            ('ROWBACKGROUNDS', (0,1), (-1,-1), [colors.white, colors.HexColor('#f8fafc')])
        ]))

        story.append(t)
        doc.build(story)
        buffer.seek(0)

        filename = f"Report_{(hospital_name or 'Hospital').replace(' ', '_')}_{target_month}.pdf"
        return StreamingResponse(buffer, media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename={filename}"})
    else:
        html_content = f"<html><body><h1>Monthly Patient Report - {hospital_name or 'Hospital'}</h1><p>City: {city} | Doctor: {doctor_name} | Month: {target_month}</p><p>Total Patients: {len(patients)}</p></body></html>"
        return HTMLResponse(content=html_content)


@app.api_route("/api/patient/download-slip", methods=["GET", "POST"])
@app.api_route("/patient/download-slip", methods=["GET", "POST"])
@app.api_route("/api/patient/download-pdf", methods=["GET", "POST"])
async def download_token_slip_pdf(
    request: Request,
    mobile: Optional[str] = Query(""),
    token_no: Optional[Union[int, str]] = Query(None),
    city: Optional[str] = Query(""),
    hospital_name: Optional[str] = Query(""),
    doctor_name: Optional[str] = Query(""),
    patient_name: Optional[str] = Query(""),
    age: Optional[Union[int, str]] = Query(None),
    gender: Optional[str] = Query(""),
    address: Optional[str] = Query(""),
    status: Optional[str] = Query(""),
    apt_id: Optional[str] = Query("")
):
    clean_mob = (mobile or "").strip()
    tok_num = int(token_no) if token_no and str(token_no).isdigit() else None
    clean_city = (city or "").lower().strip()
    clean_hosp = (hospital_name or "").strip()
    clean_doc = (doctor_name or "").strip()

    patient = await authorized_booking(
        request, appointment_id=apt_id or "", mobile=clean_mob,
        token_no=tok_num, city=clean_city, hospital=clean_hosp,
    )
    norm_city = patient.get("city", "").lower().strip()
    p_hosp = patient.get("hospital_name", hospital_name or "Hospital").strip()
    p_doc = patient.get("doctor_name", doctor_name or "Doctor").strip()

    is_emergency = check_is_emergency(norm_city, p_hosp.lower(), p_doc.lower())

    doc_obj = None
    hosp_obj = None
    if db is not None:
        try:
            doc_obj = await db.doctors.find_one({"city": norm_city, "hospital_name": p_hosp, "name": p_doc})
            hosp_obj = await db.hospitals.find_one({"city": norm_city, "name": p_hosp})
        except Exception:
            pass

    if not doc_obj:
        doc_obj = next((d for d in mem_db["doctors"] if d.get("city", "").lower() == norm_city and p_hosp.lower() in d.get("hospital_name", "").lower()), None)
    if not hosp_obj:
        hosp_obj = next((h for h in mem_db["hospitals"] if h.get("city", "").lower() == norm_city and p_hosp.lower() in h.get("name", "").lower()), None)

    dept = doc_obj.get("speciality", "General Medicine") if doc_obj else "General Medicine"
    hosp_loc = hosp_obj.get("location", "Main Branch, OPD Block") if hosp_obj else "Main OPD Block"
    hosp_mob = hosp_obj.get("mobile", "+91 9829012345") if hosp_obj else "+91 9829012345"

    p_token = patient.get("token_no", 1)
    p_status = patient.get("status", "Unpaid")
    
    # Calculate queue position
    key = f"{norm_city}_{p_hosp.lower()}_{p_doc.lower()}"
    current_live = mem_db["active_tokens"].get(key, 1) or 1
    if db is not None:
        try:
            active_doc = await db.active_tokens.find_one({"id": key})
            if active_doc:
                current_live = active_doc.get("current", 1)
        except Exception:
            pass

    active_ahead = 0
    if db is not None:
        try:
            active_ahead = await db.appointments.count_documents({
                "city": {"$regex": f"^{norm_city}$", "$options": "i"},
                "hospital_name": {"$regex": p_hosp.lower(), "$options": "i"},
                "doctor_name": {"$regex": p_doc.lower(), "$options": "i"},
                "token_no": {"$gte": current_live, "$lt": p_token},
                "status": {"$ne": "Cancelled"}
            })
        except Exception:
            pass

    if active_ahead == 0 and not is_emergency:
        active_ahead = sum(1 for a in mem_db["appointments"] if
            a.get("city", "").lower() == norm_city and
            p_hosp.lower() in a.get("hospital_name", "").lower() and
            p_doc.lower() in a.get("doctor_name", "").lower() and
            a.get("status") != "Cancelled" and
            current_live <= a.get("token_no", 0) < p_token
        )

    avg_t = int(doc_obj.get("avg_time_per_patient", 5)) if doc_obj else 5
    if p_status == "Cancelled":
        exp_time_str = "Cancelled ❌"
        queue_pos_str = "N/A (Cancelled)"
    elif is_emergency:
        exp_time_str = "🚨 Doctor in Emergency"
        queue_pos_str = f"#{active_ahead + 1} (Paused ⏸️)"
    elif p_token == current_live:
        exp_time_str = "0 Mins (Serving Now 👈)"
        queue_pos_str = "Serving Now 👈"
    else:
        exp_time_str = f"~{active_ahead * avg_t} Mins"
        queue_pos_str = f"#{active_ahead + 1} in Queue"

    booking_date_str = patient.get("booking_date") or payment_india_now().strftime("%Y-%m-%d")
    booking_time_str = patient.get("created_at", "")[11:16] if len(patient.get("created_at", "")) >= 16 else "10:00 AM"

    if HAS_REPORTLAB:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
        story = []

        styles = getSampleStyleSheet()
        h_title = ParagraphStyle('HospTitle', parent=styles['Heading1'], fontSize=18, textColor=colors.HexColor('#1e3a8a'), alignment=1, spaceAfter=4)
        h_sub = ParagraphStyle('HospSub', parent=styles['Normal'], fontSize=9, textColor=colors.HexColor('#475569'), alignment=1, spaceAfter=15)
        
        token_num_style = ParagraphStyle('TokenNum', parent=styles['Heading1'], fontSize=32, textColor=colors.HexColor('#ffffff'), alignment=1, leading=36)
        token_lbl_style = ParagraphStyle('TokenLbl', parent=styles['Normal'], fontSize=10, textColor=colors.HexColor('#cbd5e1'), alignment=1)

        story.append(Paragraph(f"<b>🏥 {p_hosp.upper()}</b>", h_title))
        story.append(Paragraph(f"{hosp_loc} • Emergency Helpline: {hosp_mob}", h_sub))
        
        # Big Token Box Header Table
        token_box_data = [
            [Paragraph("OFFICIAL OPD PATIENT TOKEN SLIP", token_lbl_style)],
            [Paragraph(f"TOKEN #{p_token}", token_num_style)]
        ]
        token_table = Table(token_box_data, colWidths=[520])
        token_table.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (-1,-1), colors.HexColor('#1e3a8a')),
            ('ALIGN', (0,0), (-1,-1), 'CENTER'),
            ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
            ('TOPPADDING', (0,0), (-1,-1), 10),
            ('BOTTOMPADDING', (0,0), (-1,-1), 12),
        ]))
        story.append(token_table)
        story.append(Spacer(1, 15))

        # Full Token Details Grid
        grid_data = [
            ["Token Number:", f"#{p_token}", "Queue Position:", queue_pos_str],
            ["Patient Name:", patient.get("patient_name", "N/A"), "Age / Gender:", f"{patient.get('age', 'N/A')} Yrs / {patient.get('gender', 'N/A')}"],
            ["Mobile Number:", patient.get("mobile", "N/A"), "Address:", patient.get("address", "Main Branch")],
            ["Doctor Name:", f"{p_doc}", "Department / Speciality:", dept],
            ["Hospital Unit:", p_hosp, "OPD Location:", hosp_loc],
            ["Booking Date:", booking_date_str, "Booking Time:", booking_time_str],
            ["Expected Wait:", exp_time_str, "Payment Status:", f"{p_status}"],
            ["Recorded OPD fee:", fee_label(patient), "", ""],
            ["Emergency Status:", "🚨 ACTIVE EMERGENCY" if is_emergency else "🟢 Normal OPD Queue", "Token Status:", p_status]
        ]

        booking_fee = patient.get("booking_fee_paise")
        paid_total = patient.get("paid_total_paise")
        if type(booking_fee) is int and type(paid_total) is int and 0 <= booking_fee <= paid_total:
            from decimal import Decimal
            grid_data.append(["Zivo booking fee:", f"INR {Decimal(booking_fee)/100:.2f}",
                              "Total paid:", f"INR {Decimal(paid_total)/100:.2f}"])

        t_grid = Table(grid_data, colWidths=[110, 150, 120, 140])
        t_grid.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (0,-1), colors.HexColor('#f1f5f9')),
            ('BACKGROUND', (2,0), (2,-1), colors.HexColor('#f1f5f9')),
            ('FONTNAME', (0,0), (0,-1), 'Helvetica-Bold'),
            ('FONTNAME', (2,0), (2,-1), 'Helvetica-Bold'),
            ('FONTSIZE', (0,0), (-1,-1), 9),
            ('TEXTCOLOR', (0,0), (-1,-1), colors.HexColor('#0f172a')),
            ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#cbd5e1')),
            ('TOPPADDING', (0,0), (-1,-1), 6),
            ('BOTTOMPADDING', (0,0), (-1,-1), 6),
        ]))
        story.append(t_grid)
        story.append(Spacer(1, 20))

        # Verification & Signature Box
        footer_style = ParagraphStyle('FootLbl', parent=styles['Normal'], fontSize=8, textColor=colors.HexColor('#64748b'), alignment=1)
        story.append(Paragraph("<b>Note:</b> Please keep this slip ready when called. Valid for OPD consultation today.", footer_style))

        doc.build(story)
        buffer.seek(0)

        filename = f"Token_Slip_{p_token}_{booking_date_str}.pdf"
        return StreamingResponse(buffer, media_type="application/pdf", headers={"Cache-Control": "no-store", "Content-Disposition": f"attachment; filename={filename}"})
    else:
        html_content = f"<html><body><h1>Token #{p_token} Slip - {p_hosp}</h1><p>Patient: {patient.get('patient_name')} | Doctor: {p_doc}</p></body></html>"
        return HTMLResponse(content=html_content)


# Serve static frontend files
if os.path.exists(os.path.join(os.path.dirname(__file__), "public")):
    app.mount("/public", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "public")), name="public")

@app.get("/", response_class=HTMLResponse)
def read_root():
    index_path = os.path.join(os.path.dirname(__file__), "public", "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            return f.read()
    return "<h1>Hospital Mega App - FastAPI Backend Running</h1>"

from zoneinfo import ZoneInfo
def payment_india_now(): return datetime.datetime.now(ZoneInfo('Asia/Kolkata'))
def payment_today(): return payment_india_now().date().isoformat()
def payment_daily_key(city,hospital,doctor,booking_date=None): return f"{city.strip().lower()}_{hospital.strip().lower()}_{doctor.strip().lower()}_{booking_date or payment_today()}"
from payments import install, patient_eta, patient_queue_eta
if db is not None: install(app,db,payment_today,payment_daily_key,payment_india_now)

@app.put("/api/admin/fee")
async def set_fee(request: Request):
    admin_auth(request)
    value = (await request.json()).get("paise")
    if type(value) is not int or value < 0: raise HTTPException(400,"Expected nonnegative paise")
    await require_db().settings.update_one({"_id":"checkout"},{"$set":{"zivo_fee":value}},upsert=True)
    return {"paise":value}

if __name__ == "__main__":
    import uvicorn
    # MUST run on port 3000 as required by container infrastructure
    port = int(os.environ.get("PORT", 3000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)


