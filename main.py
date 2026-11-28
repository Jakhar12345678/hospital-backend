import os
import io
import json
import datetime
from typing import List, Dict, Optional, Any, Union
from fastapi import FastAPI, HTTPException, status, Query, Body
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

# Lightweight health-check endpoint for external uptime monitors.
# NOTE: This endpoint alone cannot prevent Render Free from sleeping;
# an external monitor must request it periodically.
@app.get("/api/health")
@app.get("/health")
async def health_check():
    return {"status": "ok", "service": "zivo-backend", "timestamp": datetime.datetime.utcnow().isoformat() + "Z"}

# Enable CORS for all origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mongo DB Connection Configuration
MONGO_DETAILS = os.environ.get("MONGO_URI") or os.environ.get("MONGODB_URI") or "mongodb+srv://praveen:praveen123@cluster0.mongodb.net/hospital_master_db?retryWrites=true&w=majority"

client = None
db = None

if HAS_MOTOR:
    try:
        client = AsyncIOMotorClient(MONGO_DETAILS, serverSelectionTimeoutMS=3000)
        db = client.hospital_master_db
    except Exception as e:
        print("AsyncIOMotorClient connection warning:", e)

# In-Memory Backup Storage
mem_db = {
    "hospitals": [
        {
            "_id": "60d5ec49f1a2c80015f8a001",
            "city": "jaipur",
            "name": "SMS Hospital",
            "mobile": "9829012345",
            "password": "admin",
            "location": "JL N Marg, Jaipur",
            "emergency_contact": "+91 141 2560291"
        },
        {
            "_id": "60d5ec49f1a2c80015f8a002",
            "city": "jaipur",
            "name": "Fortis Escorts Hospital",
            "mobile": "9829054321",
            "password": "admin",
            "location": "JLN Marg, Malviya Nagar, Jaipur",
            "emergency_contact": "+91 141 2547000"
        }
    ],
    "doctors": [
        {
            "_id": "60d5ec49f1a2c80015f8b001",
            "city": "jaipur",
            "hospital_name": "SMS Hospital",
            "name": "Dr. Ramesh Sharma",
            "speciality": "Cardiology",
            "avg_time_per_patient": 5,
            "opd_timing": {
                "monday": "09:00 AM - 01:00 PM",
                "tuesday": "09:00 AM - 01:00 PM",
                "wednesday": "09:00 AM - 01:00 PM",
                "thursday": "09:00 AM - 01:00 PM",
                "friday": "09:00 AM - 01:00 PM",
                "saturday": "09:00 AM - 01:00 PM",
                "sunday": "Closed"
            }
        },
        {
            "_id": "60d5ec49f1a2c80015f8b002",
            "city": "jaipur",
            "hospital_name": "Fortis Escorts Hospital",
            "name": "Dr. S.K. Gupta",
            "speciality": "Orthopedics",
            "avg_time_per_patient": 5,
            "opd_timing": {
                "monday": "09:30 AM - 02:30 PM",
                "tuesday": "09:30 AM - 02:30 PM",
                "wednesday": "09:30 AM - 02:30 PM",
                "thursday": "09:30 AM - 02:30 PM",
                "friday": "09:30 AM - 02:30 PM",
                "saturday": "09:30 AM - 02:30 PM",
                "sunday": "Closed"
            }
        }
    ],
    "appointments": [],
    "counters": {},
    "active_tokens": {},
    "emergencies": {}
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
    state: str = ""
    city: str
    name: str
    mobile: str
    password: str = ""
    location: str = ""
    map_url: str = ""
    rghs: bool = False
    pmjay: bool = False

class DoctorModel(BaseModel):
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

@app.get("/api/meta/cities")
@app.get("/meta/cities")
async def get_cities():
    if db is not None:
        try:
            cities = await db.hospitals.distinct("city")
            if cities:
                return [c.capitalize() if isinstance(c, str) else c for c in cities]
        except Exception:
            pass
    raw_cities = list(set(h["city"] for h in mem_db["hospitals"]))
    return [c.capitalize() for c in raw_cities]

@app.get("/api/meta/hospitals")
@app.get("/meta/hospitals")
async def get_hospitals(city: str):
    clean_city = city.lower().strip()
    if db is not None:
        try:
            hospitals = await db.hospitals.find({"city": clean_city}).to_list(100)
            if hospitals:
                return [fix_id(h) for h in hospitals]
        except Exception:
            pass
    filtered = [fix_id(h) for h in mem_db["hospitals"] if h["city"] == clean_city]
    return filtered

@app.get("/api/meta/doctors")
@app.get("/meta/doctors")
async def get_doctors(city: str, hospital_name: str):
    clean_city = city.lower().strip()
    clean_hosp = hospital_name.strip()
    if db is not None:
        try:
            doctors = await db.doctors.find({"city": clean_city, "hospital_name": clean_hosp}).to_list(100)
            if doctors:
                return [fix_id(d) for d in doctors]
        except Exception:
            pass
    filtered = [
        fix_id(d) for d in mem_db["doctors"] 
        if d["city"] == clean_city and (clean_hosp.lower() in d["hospital_name"].lower() or d["hospital_name"].lower() in clean_hosp.lower())
    ]
    return filtered

@app.get("/api/meta/hospitals/all")
@app.get("/meta/hospitals/all")
async def get_all_hospitals():
    records = []
    if db is not None:
        try:
            records = await db.hospitals.find({}).to_list(1000)
            if records:
                safe = [fix_id(h) for h in records]
                for h in safe: h.pop("password", None)
                return safe
        except Exception as e:
            print("Mongo get_all_hospitals:", e)
    safe = [fix_id(h) for h in mem_db["hospitals"]]
    for h in safe: h.pop("password", None)
    return safe

# Also support legacy /api/hospitals & /api/doctors for full compatibility
@app.get("/api/hospitals")
@app.get("/hospitals")
async def get_hospitals_legacy(city: Optional[str] = None):
    if not city:
        if db is not None:
            try:
                hospitals = await db.hospitals.find({}).to_list(100)
                if hospitals: return [fix_id(h) for h in hospitals]
            except Exception: pass
        return [fix_id(h) for h in mem_db["hospitals"]]
    return await get_hospitals(city)

@app.get("/api/doctors")
@app.get("/doctors")
async def get_doctors_legacy(city: Optional[str] = None, hospital_name: Optional[str] = None):
    if city and hospital_name:
        return await get_doctors(city, hospital_name)
    if db is not None:
        try:
            doctors = await db.doctors.find({}).to_list(100)
            if doctors: return [fix_id(d) for d in doctors]
        except Exception: pass
    return [fix_id(d) for d in mem_db["doctors"]]

@app.post("/api/hospital/register")
@app.post("/hospital/register")
async def register_hospital(hospital: HospitalModel):
    hospital_dict = hospital.model_dump()
    hospital_dict["city"] = hospital_dict["city"].lower().strip()
    hospital_dict["state"] = hospital_dict.get("state", "").strip().title()
    
    if db is not None:
        try:
            existing = await db.hospitals.find_one({"mobile": hospital.mobile})
            if existing:
                raise HTTPException(status_code=400, detail="Mobile already registered!")
            result = await db.hospitals.insert_one(hospital_dict)
            return {"status": "success", "id": str(result.inserted_id)}
        except HTTPException:
            raise
        except Exception as e:
            print("Mongo error on register_hospital:", e)

    # In-memory fallback
    for h in mem_db["hospitals"]:
        if h.get("mobile") == hospital.mobile:
            raise HTTPException(status_code=400, detail="Mobile already registered!")
    hospital_dict["_id"] = f"hosp_{int(datetime.datetime.now().timestamp() * 1000)}"
    mem_db["hospitals"].append(hospital_dict)
    return {"status": "success", "id": hospital_dict["_id"]}

@app.put("/api/hospital/update/{hospital_id}")
@app.put("/hospital/update/{hospital_id}")
async def update_hospital(hospital_id: str, hospital: HospitalModel):
    data = hospital.model_dump()
    data["city"] = data["city"].strip().lower()
    data["state"] = data.get("state", "").strip().title()
    if not data.get("password"):
        data.pop("password", None)
    updated = False
    if db is not None:
        try:
            target = {"_id": ObjectId(hospital_id)} if ObjectId is not str else {"_id": hospital_id}
            result = await db.hospitals.update_one(target, {"$set": data})
            updated = result.modified_count > 0 or result.matched_count > 0
        except Exception as e:
            print("Mongo update hospital:", e)
    if not updated:
        for h in mem_db["hospitals"]:
            if str(h.get("_id", h.get("id"))) == str(hospital_id):
                h.update(data)
                updated = True
                break
    if not updated:
        raise HTTPException(status_code=404, detail="Hospital not found")
    return {"status": "success", "message": "Hospital details updated"}

@app.post("/api/doctor/add")
@app.post("/doctor/add")
async def add_doctor(doctor: DoctorModel):
    doc_dict = doctor.model_dump()
    doc_dict["city"] = doc_dict["city"].lower().strip()
    
    if db is not None:
        try:
            await db.doctors.insert_one(doc_dict)
            return {"status": "success", "message": f"Doctor {doctor.name} added/updated!"}
        except Exception as e:
            print("Mongo error on add_doctor:", e)

    doc_dict["_id"] = f"doc_{int(datetime.datetime.now().timestamp() * 1000)}"
    mem_db["doctors"].append(doc_dict)
    return {"status": "success", "message": f"Doctor {doctor.name} added/updated!"}

@app.put("/api/doctor/update/{doctor_id}")
@app.put("/doctor/update/{doctor_id}")
async def update_doctor(doctor_id: str, doctor: DoctorModel):
    doc_dict = doctor.model_dump()
    doc_dict["city"] = doc_dict["city"].lower().strip()
    
    if db is not None:
        try:
            await db.doctors.update_one({"_id": ObjectId(doctor_id)}, {"$set": doc_dict})
            return {"status": "success", "message": "Doctor updated successfully!"}
        except Exception as e:
            print("Mongo error update_doctor:", e)

    for d in mem_db["doctors"]:
        if str(d.get("_id")) == str(doctor_id) or str(d.get("id")) == str(doctor_id):
            d.update(doc_dict)
            return {"status": "success", "message": "Doctor updated successfully!"}
    return {"status": "success", "message": "Doctor updated successfully!"}

@app.delete("/api/doctor/delete/{doctor_id}")
@app.delete("/doctor/delete/{doctor_id}")
async def delete_doctor(doctor_id: str):
    if db is not None:
        try:
            await db.doctors.delete_one({"_id": ObjectId(doctor_id)})
            return {"status": "success", "message": "Doctor deleted successfully!"}
        except Exception as e:
            print("Mongo error delete_doctor:", e)

    mem_db["doctors"] = [d for d in mem_db["doctors"] if str(d.get("_id")) != str(doctor_id) and str(d.get("id")) != str(doctor_id)]
    return {"status": "success", "message": "Doctor deleted successfully!"}

# Helper functions for hospital-wide emergency and doctor status synchronization
def check_is_emergency(norm_city: str, clean_hosp: str, clean_doc: str) -> bool:
    if not norm_city and not clean_hosp:
        return False
    exact_key = f"{norm_city}_{clean_hosp}_{clean_doc}"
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
    exact_key = f"{norm_city}_{clean_hosp}_{clean_doc}"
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
    exact_key = f"{norm_city}_{clean_hosp}_{clean_doc}"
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
    exact_key = f"{norm_city}_{clean_hosp}_{clean_doc}"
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

@app.post("/api/appointment/book")
@app.post("/appointment/book")
async def book_token(patient: PatientModel):
    p_dict = patient.model_dump()
    norm_city = p_dict["city"].lower().strip()
    clean_hosp = p_dict["hospital_name"].lower().strip()
    clean_doc = p_dict["doctor_name"].lower().strip()
    p_dict["city"] = norm_city
    
    now = datetime.datetime.now()
    today_date = now.strftime("%Y-%m-%d")
    p_dict["created_at"] = now.isoformat()
    p_dict["month_year"] = now.strftime("%Y-%m")
    p_dict["booking_date"] = today_date
    key = f"{norm_city}_{p_dict['hospital_name']}_{p_dict['doctor_name']}"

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

            doctor = await db.doctors.find_one({"city": p_dict["city"], "hospital_name": p_dict["hospital_name"], "name": p_dict["doctor_name"]})
            is_emergency = check_is_emergency(norm_city, clean_hosp, clean_doc)
            is_avail = check_is_doc_available(norm_city, clean_hosp, clean_doc)

            counter = await db.counters.find_one_and_update(
                {"id": key}, {"$inc": {"seq": 1}}, upsert=True, return_document=True
            )
            token_no = counter["seq"]
            p_dict["token_no"] = token_no
            if not p_dict.get("status"):
                p_dict["status"] = "Paid"

            await db.appointments.insert_one(p_dict)

            active_token_doc = await db.active_tokens.find_one({"id": key})
            current_live = active_token_doc["current"] if active_token_doc else 1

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
                "live_ongoing": current_live,
                "wait_time_mins": estimated_wait_mins,
                "is_emergency": is_emergency,
                "doctor_available": is_avail
            }
        except HTTPException:
            raise
        except Exception as e:
            print("Mongo error on book_token:", e)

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

    current_live = mem_db["active_tokens"].get(key, 1) or mem_db["active_tokens"].get(f"{norm_city}_{clean_hosp}", 1)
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
        "is_emergency": is_emergency,
        "doctor_available": is_avail
    }

@app.get("/api/patient/track/{mobile}")
@app.get("/patient/track/{mobile}")
async def track_patient(mobile: str):
    clean_mob = mobile.strip()
    if db is not None:
        try:
            patient = await db.appointments.find_one({"mobile": clean_mob}, sort=[("_id", -1)])
            if patient:
                norm_city = patient.get("city", "").lower().strip()
                clean_hosp = patient.get("hospital_name", "").lower().strip()
                clean_doc = patient.get("doctor_name", "").lower().strip()

                is_emergency = check_is_emergency(norm_city, clean_hosp, clean_doc)
                is_avail = check_is_doc_available(norm_city, clean_hosp, clean_doc)

                doctor = await db.doctors.find_one({"city": patient["city"], "hospital_name": patient["hospital_name"], "name": patient["doctor_name"]})
                key = f"{norm_city}_{clean_hosp}_{clean_doc}"
                active_token_doc = await db.active_tokens.find_one({"id": key})
                current_live = active_token_doc["current"] if active_token_doc else 1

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
                    "token_no": patient.get("token_no", 1),
                    "live_ongoing": current_live,
                    "wait_time_mins": estimated_wait_mins,
                    "current_status": "🚨 EMERGENCY" if is_emergency else patient.get("status", "Paid")
                }
        except Exception as e:
            print("Mongo error track_patient:", e)

    # In-memory fallback
    patient = next((a for a in reversed(mem_db["appointments"]) if a["mobile"] == clean_mob), None)
    if not patient:
        raise HTTPException(status_code=404, detail="No active booking found!")

    norm_city = patient.get("city", "").lower().strip()
    clean_hosp = patient.get("hospital_name", "").lower().strip()
    clean_doc = patient.get("doctor_name", "").lower().strip()

    is_emergency = check_is_emergency(norm_city, clean_hosp, clean_doc)
    is_avail = check_is_doc_available(norm_city, clean_hosp, clean_doc)

    key = f"{norm_city}_{clean_hosp}_{clean_doc}"
    current_live = mem_db["active_tokens"].get(key, 1) or mem_db["active_tokens"].get(f"{norm_city}_{clean_hosp}", 1)
    
    doc = next((d for d in mem_db["doctors"] if d.get("city", "").lower() == norm_city and clean_hosp in d.get("hospital_name", "").lower()), None)
    avg_t = int(doc.get("avg_time_per_patient", 5)) if doc else 5
    waiting_count = max(0, patient.get("token_no", 1) - current_live)
    estimated_wait_mins = "Doctor in Emergency" if is_emergency else (waiting_count * avg_t)

    hosp = next((h for h in mem_db["hospitals"] if h.get("city", "").lower() == norm_city and clean_hosp in h.get("name", "").lower()), None)

    return {
        "status": "success",
        "apt_id": str(patient.get("_id") or patient.get("id")),
        "mobile": patient.get("mobile", clean_mob),
        "patient_name": patient.get("patient_name", "N/A"),
        "age": patient.get("age", "N/A"),
        "gender": patient.get("gender", "N/A"),
        "hospital_name": patient.get("hospital_name", "Hospital"),
        "hospital_location": hosp.get("location", "Main Branch") if hosp else "Main Branch",
        "doctor_name": patient.get("doctor_name", "General Doctor"),
        "doctor_spec": doc.get("speciality", "General Medicine") if doc else "General Medicine",
        "doctor_available": is_avail,
        "is_emergency": is_emergency,
        "hospital_mobile": hosp.get("mobile", "N/A") if hosp else "N/A",
        "token_no": patient.get("token_no", 1),
        "live_ongoing": current_live,
        "wait_time_mins": estimated_wait_mins,
        "current_status": "🚨 EMERGENCY" if is_emergency else patient.get("status", "Paid")
    }

class CancelAppointmentModel(BaseModel):
    id: Optional[str] = None
    token_no: Optional[Union[int, str]] = None
    mobile: Optional[str] = None
    city: Optional[str] = None
    hospital_name: Optional[str] = None
    doctor_name: Optional[str] = None

@app.post("/api/appointment/cancel")
@app.post("/appointment/cancel")
async def cancel_appointment(payload: CancelAppointmentModel):
    p_dict = payload.model_dump()
    target_id = p_dict.get("id")
    target_token = p_dict.get("token_no")
    target_mob = p_dict.get("mobile")
    target_hosp = p_dict.get("hospital_name")

    tok_int = None
    if target_token is not None and str(target_token).isdigit():
        tok_int = int(target_token)

    if db is not None:
        try:
            if target_id:
                try:
                    await db.appointments.update_one({"_id": ObjectId(target_id)}, {"$set": {"status": "Cancelled"}})
                except Exception:
                    await db.appointments.update_one({"id": target_id}, {"$set": {"status": "Cancelled"}})
                    await db.appointments.update_one({"_id": target_id}, {"$set": {"status": "Cancelled"}})
            if target_mob and tok_int:
                await db.appointments.update_one({"mobile": target_mob, "token_no": tok_int}, {"$set": {"status": "Cancelled"}})
            elif target_mob:
                await db.appointments.update_one({"mobile": target_mob}, {"$set": {"status": "Cancelled"}})
            elif tok_int and target_hosp:
                await db.appointments.update_one({"token_no": tok_int, "hospital_name": {"$regex": target_hosp, "$options": "i"}}, {"$set": {"status": "Cancelled"}})
        except Exception as e:
            print("Mongo error cancel_appointment:", e)

    for a in mem_db["appointments"]:
        match_id = target_id and (str(a.get("id")) == str(target_id) or str(a.get("_id")) == str(target_id))
        match_mob_token = target_mob and tok_int and a.get("mobile") == target_mob and (a.get("token_no") == tok_int or str(a.get("token_no")) == str(target_token))
        match_mob = target_mob and a.get("mobile") == target_mob
        match_token = tok_int and (a.get("token_no") == tok_int or str(a.get("token_no")) == str(target_token))
        if match_id or match_mob_token or match_mob or match_token:
            a["status"] = "Cancelled"

    return {"status": "success", "message": "Token cancelled successfully!"}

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
            hosp = await db.hospitals.find_one({"city": clean_city, "name": clean_hosp})
            if hosp and hosp.get("password") and hosp.get("password") != auth.password:
                raise HTTPException(status_code=401, detail="Invalid Credentials!")

            tokens = await db.appointments.find({"city": clean_city, "hospital_name": clean_hosp, "doctor_name": clean_doc}).to_list(500)
            key = f"{clean_city}_{clean_hosp}_{clean_doc}"
            active_token_doc = await db.active_tokens.find_one({"id": key})
            current_live = active_token_doc["current"] if active_token_doc else 1

            is_emergency = check_is_emergency(clean_city, clean_hosp_l, clean_doc_l)
            is_avail = check_is_doc_available(clean_city, clean_hosp_l, clean_doc_l)

            doctor = await db.doctors.find_one({"city": clean_city, "hospital_name": clean_hosp, "name": clean_doc})
            doc_fees = int(doctor.get("opd_fees", 200)) if doctor else 200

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
            print("Mongo error load_reception:", e)

    # In-memory fallback
    tokens = [fix_id(a) for a in mem_db["appointments"] if a["city"] == clean_city and clean_hosp_l in a["hospital_name"].lower() and clean_doc_l in a["doctor_name"].lower()]
    key = f"{clean_city}_{clean_hosp}_{clean_doc}"
    current_live = mem_db["active_tokens"].get(key, 1) or mem_db["active_tokens"].get(f"{clean_city}_{clean_hosp_l}", 1)
    
    is_emergency = check_is_emergency(clean_city, clean_hosp_l, clean_doc_l)
    is_avail = check_is_doc_available(clean_city, clean_hosp_l, clean_doc_l)

    doc = next((d for d in mem_db["doctors"] if d["city"] == clean_city and clean_hosp_l in d["hospital_name"].lower() and clean_doc_l in d["name"].lower()), None)
    doc_fees = doc.get("opd_fees", 200) if doc else 200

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
    act_val = action or b.get("action", "")
    token_val = target_token if target_token is not None else b.get("target_token")

    clean_city = city_val.lower().strip()
    clean_hosp = hosp_val.strip()
    clean_doc = doc_val.strip()
    clean_hosp_l = clean_hosp.lower()
    clean_doc_l = clean_doc.lower()
    key = f"{clean_city}_{clean_hosp_l}_{clean_doc_l}"

    if db is not None:
        try:
            if act_val == "next":
                set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, False)
                await db.emergencies.update_one({"id": key}, {"$set": {"active": False}}, upsert=True)
                active_token_doc = await db.active_tokens.find_one({"id": key})
                start_search = (active_token_doc["current"] + 1) if active_token_doc else 1

                next_paid = await db.appointments.find_one({
                    "city": {"$regex": f"^{clean_city}$", "$options": "i"},
                    "hospital_name": {"$regex": clean_hosp_l, "$options": "i"},
                    "doctor_name": {"$regex": clean_doc_l, "$options": "i"},
                    "token_no": {"$gte": start_search},
                    "status": "Paid"
                }, sort=[("token_no", 1)])

                if not next_paid:
                    next_paid = await db.appointments.find_one({
                        "city": {"$regex": f"^{clean_city}$", "$options": "i"},
                        "hospital_name": {"$regex": clean_hosp_l, "$options": "i"},
                        "token_no": {"$gte": start_search}
                    }, sort=[("token_no", 1)])

                next_num = next_paid["token_no"] if next_paid else start_search
                await db.active_tokens.update_one({"id": key}, {"$set": {"current": next_num}}, upsert=True)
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
                    {"city": {"$regex": f"^{clean_city}$", "$options": "i"}, "hospital_name": {"$regex": clean_hosp_l, "$options": "i"}},
                    {"$set": {"is_available": next_a}}
                )
                return {"status": "success", "doctor_available": next_a, "message": f"Doctor status updated to {'Available 🟢' if next_a else 'Not Available 🔴'}"}

            elif act_val == "set_available":
                set_doctor_availability_status(clean_city, clean_hosp_l, clean_doc_l, True)
                await db.doctors.update_many(
                    {"city": {"$regex": f"^{clean_city}$", "$options": "i"}, "hospital_name": {"$regex": clean_hosp_l, "$options": "i"}},
                    {"$set": {"is_available": True}}
                )
                return {"status": "success", "doctor_available": True, "message": "Doctor status updated to Available 🟢"}

            elif act_val == "set_unavailable":
                set_doctor_availability_status(clean_city, clean_hosp_l, clean_doc_l, False)
                await db.doctors.update_many(
                    {"city": {"$regex": f"^{clean_city}$", "$options": "i"}, "hospital_name": {"$regex": clean_hosp_l, "$options": "i"}},
                    {"$set": {"is_available": False}}
                )
                return {"status": "success", "doctor_available": False, "message": "Doctor status updated to Not Available 🔴"}

            elif act_val == "mark_paid" and token_val is not None:
                tok_num = int(token_val) if str(token_val).isdigit() else token_val
                await db.appointments.update_many(
                    {
                        "city": {"$regex": f"^{clean_city}$", "$options": "i"},
                        "hospital_name": {"$regex": clean_hosp_l, "$options": "i"},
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
                        "city": {"$regex": f"^{clean_city}$", "$options": "i"},
                        "hospital_name": {"$regex": clean_hosp_l, "$options": "i"},
                        "$or": [{"token_no": tok_num}, {"token_no": str(token_val)}, {"_id": token_val}, {"id": token_val}]
                    },
                    {"$set": {"status": "Cancelled"}}
                )
                for a in mem_db["appointments"]:
                    if str(a.get("token_no")) == str(token_val) or str(a.get("id")) == str(token_val) or str(a.get("_id")) == str(token_val):
                        a["status"] = "Cancelled"
                return {"status": "success", "message": f"Token #{token_val} Cancelled!"}
        except Exception as e:
            print("Mongo error reception_action:", e)

    # In-memory fallback
    if act_val == "next":
        set_emergency_status(clean_city, clean_hosp_l, clean_doc_l, False)
        cur_live = mem_db["active_tokens"].get(key, 1) or mem_db["active_tokens"].get(f"{clean_city}_{clean_hosp_l}", 1)
        next_live = cur_live + 1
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

@app.get("/api/reports/ledger/data")
@app.get("/reports/ledger/data")
async def get_ledger_report_data(city: str = "", hospital_name: str = "", doctor_name: str = "", month: str = ""):
    clean_city = city.strip().lower()
    clean_hospital = hospital_name.strip().lower()
    clean_doctor = doctor_name.strip().lower()
    target_month = month.strip() or datetime.datetime.now().strftime("%Y-%m")
    records = []
    if db is not None:
        try:
            query = {}
            if clean_city: query["city"] = {"$regex": f"^{clean_city}$", "$options": "i"}
            if clean_hospital: query["hospital_name"] = {"$regex": f"^{clean_hospital}$", "$options": "i"}
            if clean_doctor and clean_doctor != "all": query["doctor_name"] = {"$regex": f"^{clean_doctor}$", "$options": "i"}
            query["$or"] = [{"month_year": target_month}, {"booking_date": {"$regex": f"^{target_month}"}}, {"created_at": {"$regex": f"^{target_month}"}}]
            records = await db.appointments.find(query).sort("token_no", 1).to_list(2000)
        except Exception as e:
            print("Ledger data Mongo query:", e)
    if not records:
        records = [
            a for a in mem_db["appointments"]
            if (not clean_city or str(a.get("city","")).lower().strip() == clean_city)
            and (not clean_hospital or str(a.get("hospital_name","")).lower().strip() == clean_hospital)
            and (not clean_doctor or clean_doctor == "all" or str(a.get("doctor_name","")).lower().strip() == clean_doctor)
            and (str(a.get("booking_date","")).startswith(target_month) or str(a.get("created_at","")).startswith(target_month) or a.get("month_year") == target_month)
        ]
    records = [fix_id(r) for r in records]
    summary = {"total": len(records), "paid": sum(r.get("status")=="Paid" for r in records), "unpaid": sum(r.get("status")=="Unpaid" for r in records), "cancelled": sum(r.get("status")=="Cancelled" for r in records)}
    return {"records": records, "summary": summary, "month": target_month}

@app.api_route("/api/reception/download-pdf", methods=["GET", "POST"])
@app.api_route("/reception/download-pdf", methods=["GET", "POST"])
@app.api_route("/api/reports/ledger/pdf", methods=["GET", "POST"])
async def download_monthly_pdf(
    city: Optional[str] = Query(""), 
    hospital_name: Optional[str] = Query(""), 
    doctor_name: Optional[str] = Query(""), 
    month: Optional[str] = Query("")
):
    clean_city = (city or "").lower().strip()
    clean_hosp = (hospital_name or "").strip()
    clean_doc = (doctor_name or "").strip()
    clean_hosp_l = clean_hosp.lower()
    clean_doc_l = clean_doc.lower()
    target_month = (month or "").strip() or datetime.datetime.now().strftime("%Y-%m")

    patients = []
    if db is not None:
        try:
            query = {}
            if clean_city:
                query["city"] = {"$regex": f"^{clean_city}$", "$options": "i"}
            if clean_hosp_l:
                query["hospital_name"] = {"$regex": clean_hosp_l, "$options": "i"}
            if clean_doc_l and clean_doc_l != "all":
                query["doctor_name"] = {"$regex": clean_doc_l, "$options": "i"}
            
            if target_month:
                query["$or"] = [
                    {"month_year": target_month},
                    {"booking_date": {"$regex": f"^{target_month}"}},
                    {"created_at": {"$regex": f"^{target_month}"}}
                ]
            patients = await db.appointments.find(query).sort("token_no", 1).to_list(1000)
        except Exception as e:
            print("Mongo error PDF query:", e)

    if not patients:
        patients = [
            a for a in mem_db["appointments"]
            if (not clean_city or clean_city in a.get("city", "").lower())
            and (not clean_hosp_l or clean_hosp_l in a.get("hospital_name", "").lower() or a.get("hospital_name", "").lower() in clean_hosp_l)
            and (not clean_doc_l or clean_doc_l == "all" or clean_doc_l in a.get("doctor_name", "").lower() or "general" in a.get("doctor_name", "").lower())
            and (not target_month or a.get("booking_date", "").startswith(target_month) or a.get("created_at", "").startswith(target_month) or a.get("month_year") == target_month)
        ]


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

        story.append(Paragraph(f"<b>{hospital_name or 'HOSPITAL'} - PATIENT APPOINTMENT LEDGER</b>", header_title))
        story.append(Paragraph(f"Branch City: <b>{(city or 'All').upper()}</b> | Doctor: <b>{doctor_name or 'All'}</b> | Target Month: <b>{target_month}</b>", sub_title))
        story.append(Spacer(1, 10))

        summary_text = f"<b>Total Tokens:</b> {total_count} &nbsp;&nbsp;|&nbsp;&nbsp; <b>Paid:</b> <font color='#16a34a'>{paid_count}</font> &nbsp;&nbsp;|&nbsp;&nbsp; <b>Unpaid:</b> <font color='#ca8a04'>{unpaid_count}</font> &nbsp;&nbsp;|&nbsp;&nbsp; <b>Cancelled:</b> <font color='#dc2626'>{cancelled_count}</font>"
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
                    status_str += " (Cancelled)"
                elif status_str == "Paid":
                    status_str += " (Paid)"

                table_data.append([
                    tok_str,
                    p_info,
                    doc_info,
                    b_time,
                    status_str,
                    f"Rs {p.get('opd_fees', 200)}"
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
    mobile: Optional[str] = Query(""),
    token_no: Optional[Union[int, str]] = Query(None),
    city: Optional[str] = Query(""),
    hospital_name: Optional[str] = Query(""),
    doctor_name: Optional[str] = Query(""),
    apt_id: Optional[str] = Query("")
):
    clean_mob = (mobile or "").strip()
    tok_num = int(token_no) if token_no and str(token_no).isdigit() else None
    clean_city = (city or "").lower().strip()
    clean_hosp = (hospital_name or "").strip()
    clean_doc = (doctor_name or "").strip()

    patient = None
    if db is not None:
        try:
            q = {}
            if apt_id:
                try:
                    patient = await db.appointments.find_one({"_id": ObjectId(apt_id)})
                except Exception:
                    patient = await db.appointments.find_one({"id": apt_id})
            if not patient and clean_mob:
                if tok_num:
                    patient = await db.appointments.find_one({"mobile": clean_mob, "token_no": tok_num})
                if not patient:
                    patient = await db.appointments.find_one({"mobile": clean_mob}, sort=[("_id", -1)])
        except Exception as e:
            print("Mongo error download_slip:", e)

    if not patient:
        patient = next((
            a for a in reversed(mem_db["appointments"])
            if (clean_mob and a.get("mobile") == clean_mob) or (tok_num and a.get("token_no") == tok_num)
        ), None)

    if not patient:
        patient = {
            "token_no": tok_num or 1,
            "patient_name": "Valued Patient",
            "age": "30",
            "gender": "N/A",
            "mobile": clean_mob or "N/A",
            "address": "Main City",
            "hospital_name": hospital_name or "SMS Hospital",
            "doctor_name": doctor_name or "Dr. Ramesh Sharma",
            "city": city or "jaipur",
            "status": "Paid",
            "booking_date": datetime.datetime.now().strftime("%Y-%m-%d"),
            "created_at": datetime.datetime.now().isoformat()
        }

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
    p_status = patient.get("status", "Paid")
    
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

    booking_date_str = patient.get("booking_date") or datetime.datetime.now().strftime("%Y-%m-%d")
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
            ["Emergency Status:", "🚨 ACTIVE EMERGENCY" if is_emergency else "🟢 Normal OPD Queue", "Token Status:", p_status]
        ]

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
        return StreamingResponse(buffer, media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename={filename}"})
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

if __name__ == "__main__":
    import uvicorn
    # MUST run on port 3000 as required by container infrastructure
    port = int(os.environ.get("PORT", 3000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)
