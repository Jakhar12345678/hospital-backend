"""Zivo Route orders and signed payment notifications."""
import os, hmac, hashlib, json, uuid, datetime, re, time
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import httpx
from fastapi import HTTPException, Request, Response


def check_open(doctor, india_now):
    now = india_now()
    timing = str((doctor.get('opd_timing') or {}).get(now.strftime('%A').lower(), 'Closed'))
    end = re.split(r'\s*[-–—]\s*', timing)[-1].strip().upper()
    for fmt in ('%I:%M %p', '%I %p', '%H:%M', '%I:%M%p', '%I%p'):
        try:
            closing = datetime.datetime.combine(now.date(), datetime.datetime.strptime(end, fmt).time(),
                                                tzinfo=now.tzinfo)
            if now < closing and doctor.get('is_available') is not False:
                return closing
            break
        except ValueError:
            continue
    raise HTTPException(400, 'OPD booking closed')


def patient_eta(doctor, now, booked_day, token, current, wait_mins, *, emergency=False,
                available=True, status="Paid", anchor=None):
    from zoneinfo import ZoneInfo
    result = {"estimated_turn_at": None, "eta_state": "unavailable"}
    if status == "Cancelled":
        return dict(result, eta_state="cancelled")
    if not now.tzinfo:
        return result
    now = now.astimezone(ZoneInfo("Asia/Kolkata"))
    if booked_day != now.date().isoformat():
        return dict(result, eta_state="queue_ended")
    if emergency:
        return dict(result, eta_state="paused")
    if not doctor or available is False or doctor.get("is_available") is False or status != "Paid":
        return result
    if type(token) is not int or token < 1 or type(current) is not int or current < 0:
        return result
    if current >= token:
        return dict(result, eta_state="serving" if current == token else "called")
    if type(wait_mins) is not int or wait_mins < 0 or wait_mins > 1440:
        return result
    schedule = doctor.get("opd_timing")
    if not isinstance(schedule, dict):
        return result
    shift = schedule.get(now.strftime("%A").lower(), "")
    parts = re.split(r"\s*[-–—]\s*", str(shift).strip(), maxsplit=1)
    def boundary(value):
        for fmt in ("%I:%M %p", "%I %p", "%H:%M", "%I:%M%p", "%I%p"):
            try:
                clock = datetime.datetime.strptime(value.strip().upper(), fmt).time()
                return datetime.datetime.combine(now.date(), clock, tzinfo=now.tzinfo)
            except ValueError:
                continue
    if len(parts) != 2:
        return result
    starts, closes = map(boundary, parts)
    if starts is None or closes is None or not starts < closes or now >= closes:
        return result
    if wait_mins == 0 and now >= starts:
        return dict(result, eta_state="next")
    target = max(anchor or starts, starts) + datetime.timedelta(minutes=wait_mins)
    # Round up to a 5-minute slot without implying second-by-second accuracy.
    slot = target.replace(second=0, microsecond=0)
    if slot < target or slot.minute % 5:
        slot += datetime.timedelta(minutes=5 - slot.minute % 5)
    if slot.date() != now.date() or slot >= closes:
        return result
    if slot < now:
        return dict(result, eta_state="delayed")
    return {"estimated_turn_at": slot.isoformat(timespec="minutes"), "eta_state": "estimated"}


async def patient_queue_eta(db, appointment, doctor, now, current, *, emergency=False,
                            available=True, active=None):
    status = appointment.get("status")
    token = appointment.get("token_no")
    wait = None
    keys = ("city","hospital_name","doctor_name","booking_date")
    if (doctor and status == "Paid" and type(token) is int and type(current) is int
            and current < token and not emergency and available is not False
            and all(appointment.get(k) for k in keys)):
        query = {k:appointment[k] for k in keys}
        query.update(status="Paid", token_no={"$gt":current, "$lt":token})
        waiting = await db.appointments.count_documents(query)
        # The lower-numbered token currently being served also takes consultation time.
        waiting += int(0 < current < token)
        avg = doctor.get("avg_time_per_patient", 5)
        if type(avg) is int and 0 < avg <= 1440:
            wait = waiting * avg
    def parse_time(raw):
        if not isinstance(raw, str):
            return None
        try:
            value = datetime.datetime.fromisoformat(raw)
            return value if value.tzinfo and value <= now else None
        except ValueError:
            return None
    anchor = (parse_time((active or {}).get("called_at")) if current
              else parse_time(appointment.get("created_at")))
    # Older queue records do not have a call timestamp. Wait for a new call
    # rather than slipping the clock-time promise by every polling interval.
    if current and anchor is None:
        wait = None
    return patient_eta(doctor, now, appointment.get("booking_date"), token, current, wait,
                       emergency=emergency, available=available, status=status, anchor=anchor)


RECOVERY_SECONDS = 15 * 60

def recovery_token(reference, expires):
    secret = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
    if not secret:
        return None
    value = f"zivo/status-only-recovery/v1:{reference}:{expires}".encode()
    return hmac.new(secret.encode(), value, hashlib.sha256).hexdigest()

def recovery_fields(reference, cutoff=None, booking_time=None):
    now = int(time.time())
    detail_expiry = now + RECOVERY_SECONDS
    expiry = detail_expiry
    if type(cutoff) is int and booking_time and booking_time.tzinfo:
        midnight = datetime.datetime.combine(booking_time.date() + datetime.timedelta(days=1),
                                              datetime.time.min, tzinfo=booking_time.tzinfo)
        # Extend only the status-only view, not private details or PDF access.
        expiry = max(detail_expiry, min(cutoff + 30 * 60, int(midnight.timestamp()), now + 16 * 3600))
    token = recovery_token(reference, expiry)
    return {} if not token else {"recovery_expires": expiry, "detail_expires": detail_expiry,
                                 "recovery_digest": hashlib.sha256(token.encode()).hexdigest()}

def checkout_price(fee, platform, gateway_rate, route_rate):
    if (fee <= 0 or platform < 0 or not gateway_rate.is_finite() or not route_rate.is_finite()
            or not 0 <= gateway_rate < 1 or not 0 <= route_rate < 1):
        raise ValueError("Invalid checkout fees")
    route_fee = int((Decimal(fee) * route_rate).to_integral_value(rounding=ROUND_CEILING))
    base = fee + platform + route_fee
    total = int((Decimal(base) / (1 - gateway_rate)).to_integral_value(rounding=ROUND_CEILING))
    return {"amount": total, "gateway_fee": total - base, "route_fee": route_fee}


def booking_fee_enabled(hospital):
    ids = {v.strip() for v in os.getenv("ZIVO_BOOKING_FEE_CLINIC_IDS", "").split(",") if v.strip()}
    return str(hospital["_id"]) in ids


async def booking_quote(db, hospital, doctor):
    try:
        fee = int(Decimal(str(doctor["opd_fees"])) * 100)
        if fee <= 0:
            raise ValueError()
        if booking_fee_enabled(hospital):
            platform = (fee * 5 + 50) // 100
            return dict(hospital_fee=fee, zivo_fee=platform, amount=fee+platform,
                        gateway_fee=0, route_fee=0, pricing_model="booking-v1")
        settings = await db.settings.find_one({"_id":"checkout"}) or {}
        platform = int(settings.get("zivo_fee", os.getenv("ZIVO_FEE_PAISE","0")))
        rate = Decimal(os.getenv("ZIVO_GATEWAY_RATE", "0"))
        return dict(hospital_fee=fee, zivo_fee=platform, pricing_model="legacy",
                    **checkout_price(fee, platform, rate, Decimal("0")))
    except (ArithmeticError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(503, "Invalid fee configuration") from exc


def booking_price_key(price):
    return f'{price["pricing_model"]}:{price["hospital_fee"]}:{price["zivo_fee"]}:{price["amount"]}'


def native_test_config():
    if os.getenv("ZIVO_NATIVE_CHECKOUT_MODE") != "test":
        return None
    key = os.getenv("RAZORPAY_KEY_ID", "")
    gate = os.getenv("ZIVO_NATIVE_QA_GATE_DIGEST", "")
    secret = os.getenv("ZIVO_NATIVE_QA_SIGNING_SECRET", "")
    recipient = os.getenv("ZIVO_NATIVE_QA_TEST_RECIPIENT", "")
    if not (re.fullmatch(r"rzp_test_[A-Za-z0-9]{6,64}",key)
            and re.fullmatch(r"[0-9a-f]{64}",gate)
            and re.fullmatch(r"[0-9a-f]{64}",secret)
            and re.fullmatch(r"acc_[A-Za-z0-9]{8,64}",recipient)):
        raise HTTPException(503,"Android Test checkout is not configured")
    return key,gate,secret,recipient


def native_test_capability(intent, config):
    ref, order = intent.get("_id", ""), intent.get("order_id", "")
    expires = intent.get("native_test_expires")
    if not (re.fullmatch(r"[0-9a-f]{32}",ref) and re.fullmatch(r"order_[A-Za-z0-9]{6,64}",order)
            and type(expires) is int and expires > int(time.time())
            and intent.get("state") == "pending" and not intent.get("native_test_claimed")
            and intent.get("linked_account_id") == config[3]):
        return None
    fee, platform, total = (intent.get(k) for k in ("hospital_fee","zivo_fee","amount"))
    if (any(type(n) is not int for n in (fee,platform,total))
            or not 0 < fee <= total <= 1000000 or platform < 0 or fee+platform != total):
        return None
    payload = f"zivo/android/test/v1:{ref}:{order}:{config[0]}:{fee}:{platform}:{total}:{expires}"
    return ref + hmac.new(bytes.fromhex(config[2]),payload.encode("ascii"),hashlib.sha256).hexdigest()[:32]


def quote(intent, native=None):
    fee = intent["hospital_fee"]
    platform = intent["zivo_fee"]
    total = intent["amount"]
    result = {"reference":intent["_id"],"order_id":intent["order_id"],"key_id":os.getenv("RAZORPAY_KEY_ID"),"hospital_fee":fee,"zivo_fee":platform,"gateway_fee":intent.get("gateway_fee",total-fee-platform),"route_fee":intent.get("route_fee",0),"pricing_model":intent.get("pricing_model","legacy"),"total":total}
    if type(intent.get("booking_cutoff")) is int:
        result["checkout_expires_at"] = intent["booking_cutoff"]
    expires = intent.get("recovery_expires", 0)
    token = recovery_token(intent["_id"], expires) if expires > time.time() else None
    if token and hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), intent.get("recovery_digest", "")):
        result.update(recovery_token=token, recovery_expires=expires)
    if native is not None:
        result.pop("key_id", None)
        result.pop("order_id", None)
        token = native_test_capability(intent,native)
        if token is not None:
            result["native_capability"] = token
    return result

def install(app, db, today, daily_key, india_now):
    async def gateway(method, path, data=None):
        key = os.getenv('RAZORPAY_KEY_ID', '')
        secret = os.getenv('RAZORPAY_KEY_SECRET', '')
        if not key or not secret:
            raise HTTPException(503, 'Configure Razorpay credentials')
        try:
            async with httpx.AsyncClient(timeout=20, auth=(key, secret)) as c:
                response = await c.request(method, 'https://api.razorpay.com/v1/' + path, json=data)
            if method == "POST" and path == "orders" and response.status_code in (400,401,403,422):
                raise HTTPException(422,"Provider rejected order creation")
            if not 200 <= response.status_code < 300:
                raise HTTPException(503,"Payment provider temporarily unavailable")
            result=response.json()
            if not isinstance(result,dict): raise ValueError
            return result
        except (httpx.HTTPError,ValueError):
            raise HTTPException(503,"Payment provider outcome unavailable") from None

    async def recover_mapping(order_id,reference=None):
        if not re.fullmatch(r"order_[A-Za-z0-9_]+",order_id):
            raise HTTPException(400,"Invalid order identifier")
        order=await gateway("GET","orders/"+order_id+"/?expand[]=transfers")
        receipt=order.get("receipt")
        if order.get("id")!=order_id:
            raise HTTPException(503,"Order lookup incomplete")
        if reference and receipt!=reference: raise HTTPException(409,"Order receipt mismatch")
        if not isinstance(receipt,str): return None
        intent=await db.payment_intents.find_one({"_id":receipt})
        if not intent or not intent.get("booking_slot"): return None
        transfers=(order.get("transfers") or {}).get("items") or []
        matching=[t for t in transfers if t.get("recipient")==intent["linked_account_id"] and t.get("currency")=="INR" and t.get("amount")==intent["hospital_fee"]]
        if order.get("currency")!="INR" or order.get("amount")!=intent["amount"] or len(transfers)!=1 or len(matching)!=1:
            raise HTTPException(503,"Order details await reconciliation")
        await db.payment_intents.update_one({"_id":receipt,"order_id":{"$exists":False},"state":{"$in":["creating","order_unknown"]}},{"$set":{"order_id":order_id,"state":"pending","settlement_status":"pending"}})
        saved=await db.payment_intents.find_one({"_id":receipt,"order_id":order_id})
        if not saved: raise HTTPException(503,"Order mapping awaits reconciliation")
        return saved

    @app.get("/api/admin/payment-reviews")
    async def payment_reviews(request:Request):
        from main import admin_auth
        admin_auth(request)
        return await db.payment_intents.find({"state":{"$in":["creating","order_unknown","review"]}},{"state":1,"date":1,"amount":1,"order_id":1,"payment_id":1,"review_reason":1}).to_list(None)

    @app.post("/api/admin/payment-reviews/{reference}/reconcile")
    async def reconcile(reference:str,request:Request):
        from main import admin_auth
        admin_auth(request)
        body=await request.json()
        result=await recover_mapping(str(body.get("order_id","")),reference)
        if not result: raise HTTPException(404,"Matching checkout unavailable")
        return {"state":result["state"]}

    def match(value):
        return {'$regex':'^'+re.escape(value.strip())+'$','$options':'i'}

    @app.get('/api/v2/payment/quote')
    async def preview_quote(city: str, hospital_name: str, doctor_name: str):
        from fastapi.responses import JSONResponse
        hospital = await db.hospitals.find_one({
            "city":match(city), "name":match(hospital_name),
            "approval_status":{"$nin":["pending","rejected","suspended"]}})
        doctor = await db.doctors.find_one({"city":match(city), "hospital_name":match(hospital_name),
                                           "name":match(doctor_name)})
        if not hospital or not doctor:
            raise HTTPException(404,"Doctor unavailable")
        price = await booking_quote(db, hospital, doctor)
        return JSONResponse({**price, "price_key":booking_price_key(price)},
                            headers={"Cache-Control": "no-store"})

    @app.post('/api/v2/payment/start')
    async def start(request: Request, response: Response):
        response.headers["Cache-Control"]="no-store"
        native=native_test_config()
        if native is not None:
            gate=request.headers.get("X-Zivo-Native-QA","")
            if not re.fullmatch(r"[0-9a-f]{64}",gate) or not hmac.compare_digest(
                    hashlib.sha256(gate.encode("ascii")).hexdigest(),native[1]):
                raise HTTPException(404,"Not found")
        p = await request.json()
        if not isinstance(p,dict):
            raise HTTPException(400,"Invalid booking")
        if native is not None:
            fixture={"city":"qa-city","hospital_name":"Zivo Test Clinic","doctor_name":"Test Doctor"}
            if any(p.get(k)!=v for k,v in fixture.items()):
                raise HTTPException(400,"Only the Android synthetic fixture is allowed")
            p={**fixture,"patient_name":"Synthetic QA Patient","mobile":"0000000000"}
        fields = ('city','hospital_name','doctor_name','patient_name','mobile','age','gender','address')
        p = {k:p.get(k,'') for k in fields}
        if not all(isinstance(p[k],str) and p[k].strip() for k in fields[:5]):
            raise HTTPException(400,'Missing booking details')
        for field in fields[:5]: p[field]=p[field].strip()
        p['city'] = p['city'].lower()
        q = {k:p[k] for k in ('city','hospital_name','doctor_name','mobile')}
        q['booking_date'] = today()
        if await db.appointments.find_one(q):
            raise HTTPException(409,'Booking already exists')
        hospital = await db.hospitals.find_one({'city':match(p['city']),'name':match(p['hospital_name']),'approval_status':{'$nin':['pending','rejected','suspended']}})
        if not hospital or not hospital.get('linked_account_id'): raise HTTPException(409,'Hospital payment account not ready')
        if native is not None and hospital["linked_account_id"] != native[3]:
            raise HTTPException(404,"Not found")
        if await activation(db,hospital) != "activated":
            raise HTTPException(409,"Hospital payment account activation pending")
        doctor = await db.doctors.find_one({'city':match(p['city']),'hospital_name':match(p['hospital_name']),'name':match(p['doctor_name'])})
        if doctor:
            p.update(hospital_name=hospital['name'],doctor_name=doctor['name'])
            q.update(hospital_name=hospital['name'],doctor_name=doctor['name'])
        if not doctor or doctor.get('opd_fees') is None:
            raise HTTPException(400,'Doctor fee must be configured')
        now = india_now()
        if q["booking_date"] != now.date().isoformat():
            raise HTTPException(409, "Booking day changed. Review availability again.")
        deadline = check_open(doctor, lambda: now)
        cutoff_data = {"booking_cutoff": int(deadline.timestamp()), "doctor_id": doctor["_id"]}
        price = await booking_quote(db, hospital, doctor)
        fee, total = price["hospital_fee"], price["amount"]
        if native is not None and (price["pricing_model"] != "booking-v1"
                or total != fee + price["zivo_fee"] or not 0 < fee <= total <= 1000000):
            raise HTTPException(409,"Android Test quote unavailable")
        if price["pricing_model"] == "booking-v1" and request.headers.get("X-Zivo-Accepted-Price") != booking_price_key(price):
            raise HTTPException(409, "Booking price changed or was not reviewed. Review the total before continuing.")
        from pymongo.errors import DuplicateKeyError
        key = os.getenv("RAZORPAY_KEY_SECRET")
        if not key or not os.getenv("RAZORPAY_KEY_ID"): raise HTTPException(503,"Configure Razorpay credentials")
        # A unique booking slot and an independent opaque public reference.
        slot = hashlib.sha256(json.dumps(q,sort_keys=True).encode()).hexdigest()
        retry_key = request.headers.get("Idempotency-Key","")[:128]
        ref = uuid.uuid4().hex
        recovery = recovery_fields(ref, cutoff_data["booking_cutoff"], now)
        await db.payment_intents.create_index("booking_slot",unique=True,sparse=True)
        if recovery:
            await db.payment_intents.create_index("recovery_digest",unique=True,sparse=True)
        if india_now() >= deadline:
            raise HTTPException(400, "OPD booking closed")
        try:
            await db.payment_intents.insert_one({"_id":ref,"booking_slot":slot,"retry_key":retry_key,"patient":p,"date":q["booking_date"],**price,"state":"creating","linked_account_id":hospital["linked_account_id"],**cutoff_data,**recovery})
        except DuplicateKeyError:
            prior = await db.payment_intents.find_one({"booking_slot":slot})
            if not prior or not retry_key or not hmac.compare_digest(retry_key,prior.get("retry_key","")) or not prior.get("order_id"):
                raise HTTPException(409,"Checkout already started for this booking")
            if prior.get("state") not in ("pending", "failed"):
                raise HTTPException(409, "Check the existing payment before paying again")
            if type(prior.get("booking_cutoff")) is int and india_now().timestamp() >= prior["booking_cutoff"]:
                raise HTTPException(400, "OPD booking closed")
            return quote(prior,native)
        unmapped={"_id":ref,"state":"creating","order_id":{"$exists":False}}
        try:
            order=await gateway("POST","orders",{"amount":total,"currency":"INR","receipt":ref,"partial_payment":False,"transfers":[{"account":hospital["linked_account_id"],"amount":fee,"currency":"INR"}]})
            if not isinstance(order.get("id"),str) or not order["id"].startswith("order_"):
                raise HTTPException(503,"Order creation outcome unavailable")
        except HTTPException as exc:
            if exc.status_code==422:
                await db.payment_intents.update_one(unmapped,{"$set":{"state":"order_rejected"},"$unset":{"booking_slot":""}})
                raise
            await db.payment_intents.update_one(unmapped,{"$set":{"state":"order_unknown","review_reason":"order_creation_uncertain"}})
            raise HTTPException(503,"Checkout awaits provider reconciliation") from None
        saved={"order_id":order["id"],"state":"pending","settlement_status":"pending"}
        if native is not None:
            saved["native_test_expires"]=min(int(time.time())+5*60,cutoff_data["booking_cutoff"])
        await db.payment_intents.update_one(unmapped,{"$set":saved})
        return quote({"_id":ref,"linked_account_id":hospital["linked_account_id"],
                      **saved,**price,**cutoff_data,**recovery},native)

    @app.post("/api/v2/payment/native-checkout/claim")
    async def native_test_claim(request: Request, response: Response):
        config=native_test_config()
        token=request.headers.get("authorization","")
        response.headers["Cache-Control"]="no-store"
        if config is None or not re.fullmatch(r"Bearer [0-9a-f]{64}",token):
            raise HTTPException(404,"Not found")
        ref=token[7:39]
        intent=await db.payment_intents.find_one({"_id":ref,"state":"pending"})
        expected=native_test_capability(intent,config) if intent else None
        if expected is None or not hmac.compare_digest(token[7:],expected):
            raise HTTPException(404,"Not found")
        order=await gateway("GET","orders/"+intent["order_id"])
        if any(order.get(k)!=v for k,v in {"id":intent["order_id"], "receipt":ref,
            "amount":intent["amount"], "amount_paid":0, "currency":"INR", "status":"created"}.items()):
            raise HTTPException(409,"Check existing payment status before attempting checkout")
        from pymongo import ReturnDocument
        claimed=await db.payment_intents.find_one_and_update({
            "_id":ref,"state":"pending","order_id":intent["order_id"],
            "native_test_claimed":{"$ne":True},
            "native_test_expires":{"$gt":int(time.time())}
        },{"$set":{"native_test_claimed":True}},return_document=ReturnDocument.AFTER)
        if claimed is None:
            raise HTTPException(409,"Checkout already claimed; check status")
        return {"key_id":config[0],"order_id":claimed["order_id"],"currency":"INR",
                "total":claimed["amount"],"hospital_fee":claimed["hospital_fee"],"zivo_fee":claimed["zivo_fee"],
                "checkout_expires_at":min(claimed["booking_cutoff"],claimed["native_test_expires"])}

    @app.post('/api/v2/payment/webhook')
    async def webhook(request: Request):
        raw = await request.body(); secret = os.getenv('RAZORPAY_WEBHOOK_SECRET','')
        sig = request.headers.get('X-Razorpay-Signature','')
        if not secret or not hmac.compare_digest(hmac.new(secret.encode(),raw,hashlib.sha256).hexdigest(),sig):
            raise HTTPException(401,'Invalid webhook signature')
        event = json.loads(raw)
        kind = event.get("event")
        if kind not in ("payment.captured","payment.failed"):
            return {"ok":True}
        payment = event["payload"]["payment"]["entity"]
        if not payment.get("order_id"): return {"ok":True}
        intent = await db.payment_intents.find_one({"order_id":payment["order_id"]})
        if not intent:
            intent=await recover_mapping(payment["order_id"])
            if not intent: return {"ok":True}
        if kind == "payment.failed":
            await db.payment_intents.update_one({"_id":intent["_id"],"state":"pending"},{"$set":{"state":"failed"}})
            return {"ok":True}
        verified = await gateway("GET","payments/"+payment["id"])
        expected = {"id":payment["id"],"order_id":intent["order_id"],"status":"captured","amount":intent["amount"],"currency":"INR"}
        if any(entity.get(k)!=v for entity in (verified,payment) for k,v in expected.items()):
            raise HTTPException(409,"Payment verification mismatch")
        async def commit(session):
            fresh = await db.payment_intents.find_one({'_id':intent['_id']},session=session)
            if fresh['state'] in ('confirmed','review'): return
            p = dict(fresh['patient']); q = {k:p[k] for k in ('city','hospital_name','doctor_name','mobile')}; q['booking_date']=fresh['date']
            # Razorpay may deliver a valid capture after hours. Never create a new
            # token after the clinic closes. Preserve the captured payment for staff
            # reconciliation; this endpoint does not refund or reverse transfers.
            reason = None
            current_deadline = None
            cutoff = fresh.get("booking_cutoff")
            if fresh["date"] != india_now().date().isoformat():
                reason = "capture_after_booking_day"
            elif cutoff is not None and (type(cutoff) is not int or cutoff <= 0):
                reason = "capture_cutoff_unavailable"
            else:
                doctor_q = {"city": match(p["city"]), "hospital_name": match(p["hospital_name"]),
                            "name":match(p["doctor_name"])}
                if "doctor_id" in fresh:
                    doctor_q["_id"] = fresh["doctor_id"]
                doctor = await db.doctors.find_one(doctor_q, session=session)
                if not doctor:
                    reason = "capture_doctor_unavailable"
                else:
                    try:
                        current_deadline = check_open(doctor, india_now)
                    except HTTPException:
                        reason = "capture_after_opd_cutoff"
                if reason is None and await db.appointments.find_one(q, session=session):
                    reason = "existing_booking"
            final_now = india_now()
            if fresh["date"] != final_now.date().isoformat():
                reason = "capture_after_booking_day"
            elif reason is None and (final_now >= current_deadline or
                                     (cutoff is not None and final_now.timestamp() >= cutoff)):
                reason = "capture_after_opd_cutoff"
            if reason:
                await db.payment_intents.update_one({"_id":fresh["_id"]}, {"$set":{
                    "state":"review", "review_reason":reason, "payment_id":payment["id"]
                }}, session=session)
                return
            key = daily_key(p['city'], p['hospital_name'], p['doctor_name'], fresh["date"])
            counter = await db.counters.find_one_and_update({'id':key},{'$inc':{'seq':1}},upsert=True,return_document=True,session=session)
            p.update(opd_fees=fresh['hospital_fee']/100,status='Paid',token_no=counter['seq'],booking_date=fresh['date'],month_year=fresh['date'][:7],created_at=final_now.isoformat(),payment_id=payment['id'])
            if fresh.get("pricing_model") == "booking-v1":
                p.update(booking_fee_paise=fresh["zivo_fee"], paid_total_paise=fresh["amount"])
            await db.appointments.insert_one(p,session=session)
            await db.payment_intents.update_one({'_id':fresh['_id']},{'$set':{'state':'confirmed','token_no':p['token_no'],'payment_id':payment['id']}},session=session)
        async with await db.client.start_session() as session:
            await session.with_transaction(commit)
        return {'ok':True}

    @app.post('/api/v2/payment/recovery-status')
    async def recovery_status(request: Request):
        from fastapi.responses import JSONResponse
        headers = {"Cache-Control": "no-store"}
        token = request.headers.get("X-Zivo-Recovery", "")
        missing = {"detail": "Saved payment status expired or unavailable"}
        if not re.fullmatch(r"[0-9a-f]{64}", token):
            return JSONResponse(missing, status_code=404, headers=headers)
        data = await db.payment_intents.find_one({
            "recovery_digest": hashlib.sha256(token.encode()).hexdigest(),
            "recovery_expires": {"$gt": int(time.time())}
        }, {"_id": 0, "state": 1, "token_no": 1, "payment_id": 1})
        if not data:
            return JSONResponse(missing, status_code=404, headers=headers)
        confirmed = data["state"] == "confirmed"
        result = {"state": data["state"], "token_no": data.get("token_no") if confirmed else None}
        if confirmed and isinstance(data.get("payment_id"), str):
            fields = ("city", "hospital_name", "doctor_name", "booking_date", "created_at", "token_no", "status")
            ticket = await db.appointments.find_one({"payment_id":data["payment_id"]},
                {"_id":0, **{k:1 for k in fields}}) or {}
            if all(ticket.get(k) for k in fields[:4]):
                city, clinic, doctor_name, day = (ticket[k] for k in fields[:4])
                active = await db.active_tokens.find_one({"id":daily_key(city,clinic,doctor_name,day)}) or {}
                doctor = await db.doctors.find_one({"city":city,"hospital_name":clinic,"name":doctor_name}) or {}
                normal = [v.strip().lower() for v in (city,clinic,doctor_name)]
                emergency = await db.emergencies.find_one({"id":"_".join(normal)})
                if emergency is None:
                    emergency = await db.emergencies.find_one({"id":"_".join(normal[:2])})
                result.update(await patient_queue_eta(db,ticket,doctor,india_now(),active.get("current",0),
                    emergency=bool(emergency and emergency.get("active")),active=active))
        return JSONResponse(result, headers=headers)

    @app.get('/api/v2/payment/status/{reference}')
    async def status(reference: str, response: Response):
        p = await db.payment_intents.find_one({'_id':reference})
        if not p: raise HTTPException(404,'Unknown payment')
        if p["state"]=="confirmed" and p.get("settlement_status")!="settled" and p.get("order_id"):
            try:
                order = await gateway("GET","orders/"+p["order_id"]+"/?expand[]=transfers")
                transfers = order.get("transfers") or {}
                for transfer in transfers.get("items",[]):
                    if transfer.get("recipient")==p["linked_account_id"] and transfer.get("amount")==p["hospital_fee"] and transfer.get("currency")=="INR":
                        p["settlement_status"] = transfer.get("settlement_status") or "pending"
                        await db.payment_intents.update_one({"_id":reference},{"$set":{"settlement_status":p["settlement_status"],"transfer_id":transfer["id"]}})
                        break
            except (HTTPException,httpx.HTTPError):
                pass
        ticket = None
        if p['state']=='confirmed':
            ticket=await db.appointments.find_one({'payment_id':p['payment_id']})
            if ticket:
                ticket['apt_id']=str(ticket.pop('_id'))
                key=daily_key(ticket['city'],ticket['hospital_name'],ticket['doctor_name'],ticket['booking_date'])
                active=await db.active_tokens.find_one({'id':key}) or {}
                ticket['live_ongoing']=active.get('current',0)
                queue={k:ticket[k] for k in ('city','hospital_name','doctor_name','booking_date')}
                queue.update(status='Paid',token_no={'$gt':ticket['live_ongoing'],'$lt':ticket['token_no']})
                doctor=await db.doctors.find_one({'city':ticket['city'],'hospital_name':ticket['hospital_name'],'name':ticket['doctor_name']}) or {}
                ticket['wait_time_mins']=await db.appointments.count_documents(queue)*int(doctor.get('avg_time_per_patient',5))
                ticket['doctor_available']=doctor.get('is_available',True)
                parts = [str(ticket[k]).strip().lower() for k in ("city", "hospital_name", "doctor_name")]
                emergency = await db.emergencies.find_one({"id":"_".join(parts)})
                if emergency is None:
                    emergency = await db.emergencies.find_one({"id":"_".join(parts[:2])})
                ticket["is_emergency"] = bool(emergency and emergency.get("active"))
                ticket.update(await patient_queue_eta(db, ticket, doctor, india_now(), ticket["live_ongoing"],
                    emergency=ticket["is_emergency"], available=ticket["doctor_available"], active=active))
        detail_expiry = p.get("detail_expires", p.get("recovery_expires", 0))
        if ticket and (type(detail_expiry) is not int or detail_expiry <= int(time.time())):
            # Still return the token/clock estimate for the same opaque reference,
            # but no name, contact data, address, or appointment identifier.
            keys = ("token_no","live_ongoing","doctor_available","is_emergency","estimated_turn_at","eta_state")
            ticket = {k:ticket[k] for k in keys if k in ticket}
        response.headers["Cache-Control"] = "no-store"
        return {'ticket':ticket,'state':p['state'],'token_no':p.get('token_no'),
                'settlement_status':p.get('settlement_status','unknown')}


ROUTE_STAGES = {
    "linked_account_id":"Create linked account",
    "stakeholder_id":"Create stakeholder",
    "product_id":"Request Route product",
    "bank_details":"Submit settlement bank details",
    "activation":"Check activation",
}
ROUTE_REASONS = {
    "credentials_missing":"Razorpay keys are not configured on the server.",
    "authentication":"Check the Razorpay API keys and their mode.",
    "access":"Check Route / Marketplace API access for this Razorpay merchant.",
    "duplicate_email":"Razorpay reports an existing account for this email. Verify it in the Razorpay Dashboard before proceeding.",
    "reference_not_enabled":"Razorpay rejected the optional account reference.",
    "rejected":"Razorpay rejected the request. Check the submitted details.",
    "uncertain":"Razorpay did not confirm the outcome. Verify in the Razorpay Dashboard before creating anything again.",
    "unavailable":"Razorpay did not return a usable response. Try checking again.",
    "consent_required":"This saved hospital has no Route consent. Open Hospital > Edit, fill its payment details and accept Route terms before saving.",
    "address_line2_required":"Enter the hospital’s actual registered address line 2 (locality, floor, or landmark) under Hospital > Edit my hospital, then retry.",
    "missing_details":"Complete the hospital's onboarding details before retrying.",
}
ROUTE_FIELDS = frozenset({
    "reference_id","email","phone","type","legal_business_name","contact_name","business_type",
    "profile.category","profile.subcategory","profile.addresses.registered.street1","profile.addresses.registered.street2",
    "profile.addresses.registered.city","profile.addresses.registered.state",
    "profile.addresses.registered.postal_code","profile.addresses.registered.country",
    "legal_info.pan","legal_info.gst","kyc.pan","product_name","tnc_accepted",
    "settlements.account_number","settlements.ifsc_code","settlements.beneficiary_name",
    "name","postal_code","state","city","pan","gst","ifsc_code","account_number","beneficiary_name",
})


class RouteError(HTTPException):
    def __init__(self, status, reason, provider_status=None, field=None):
        super().__init__(status, "Route request unavailable or requires review")
        self.reason = reason
        self.provider_status = provider_status
        self.field = field


def route_rejection(response):
    # Inspect Razorpay text locally to classify known cases. Never store or
    # return the raw text, which can contain an email, bank data or account ID.
    try:
        body = response.json()
        error = body.get("error", {}) if isinstance(body, dict) else {}
        if not isinstance(error, dict):
            error = {}
    except ValueError:
        error = {}
    description = str(error.get("description", ""))[:1500].lower()
    field = error.get("field")
    status = response.status_code
    if status == 401 or "api key/secret" in description or "authentication failed" in description:
        reason = "authentication"
    elif status in (403, 404) or "marketplace feature" in description or "requested url was not found" in description:
        reason = "access"
    elif "route code support" in description or "account_code is not allowed" in description:
        reason = "reference_not_enabled"
    elif "email" in description and ("already exists" in description or "already in use" in description):
        reason = "duplicate_email"
    else:
        reason = "rejected"
    return RouteError(422, reason, status, field if isinstance(field,str) and field in ROUTE_FIELDS else None)


def admin_route_diagnostic(h):
    record = h.get("route_diagnostic")
    reason = record.get("reason") if isinstance(record,dict) else None
    if (h.get("route_consent") and not h.get("linked_account_id") and not h.get("route_inflight")
        and not str(h.get("address_line2") or "").strip() and reason not in ("duplicate_email","uncertain")):
        record = {"stage":"linked_account_id","reason":"address_line2_required"}
    if not isinstance(record,dict):
        if h.get("route_inflight") in ROUTE_STAGES:
            record = {"stage":h["route_inflight"],"reason":"uncertain"}
        elif not h.get("route_consent") and not h.get("bank_submitted"):
            record = {"stage":"linked_account_id","reason":"consent_required"}
        else:
            return None
    stage, reason = record.get("stage"), record.get("reason")
    if not isinstance(stage,str) or not isinstance(reason,str) or stage not in ROUTE_STAGES or reason not in ROUTE_REASONS:
        return None
    status, field = record.get("provider_status"), record.get("field")
    return {
        "stage":ROUTE_STAGES[stage], "message":ROUTE_REASONS[reason],
        "provider_status":status if type(status) is int and 400 <= status <= 599 else None,
        "field":field if isinstance(field,str) and field in ROUTE_FIELDS else None,
    }


async def route_request(method, path, payload=None):
    key = os.getenv("RAZORPAY_KEY_ID")
    secret = os.getenv("RAZORPAY_KEY_SECRET")
    if not key or not secret:
        raise RouteError(503,"credentials_missing")
    try:
        async with httpx.AsyncClient(timeout=20,auth=(key,secret)) as client:
            response = await client.request(method,"https://api.razorpay.com/v2/"+path,json=payload)
        if response.status_code in (400,401,403,404,422):
            raise route_rejection(response)
        if not 200 <= response.status_code < 300:
            raise RouteError(502,"unavailable",response.status_code)
        result = response.json()
        if not isinstance(result,dict):
            raise ValueError
        return result
    except (httpx.RequestError,ValueError):
        raise RouteError(502,"unavailable") from None

async def activation(db,hospital):
    account = hospital.get("linked_account_id")
    product = hospital.get("product_id")
    if not account or not product:
        return "incomplete"
    result = await route_request("GET",f"accounts/{account}/products/{product}")
    state = result.get("activation_status","unknown")
    await db.hospitals.update_one({"_id":hospital["_id"]},{"$set":{"route_status":state},"$unset":{"route_diagnostic":""}})
    return state

def validate_kyc(h):
    business = h.get("business_type")
    company = {"partnership","public_limited","private_limited","llp","trust","ngo","society","educational_institutes"}
    if business in company:
        required = {"business_pan","gst"}
    elif business in ("individual","not_yet_registered"):
        required = {"owner_pan"}
    elif business == "proprietorship":
        required = set()
    else:
        raise HTTPException(400,"Select a supported business type")
    if any(not h.get(key) for key in required):
        raise HTTPException(400,"Provide the required tax details for this business type")
    for key in {"business_pan","gst","owner_pan"} - required:
        h.pop(key,None)

def route_requires_approval():
    # Set explicitly when opening staffed onboarding; leave legacy services unchanged.
    return os.getenv("ZIVO_ROUTE_REQUIRE_CLINIC_APPROVAL") == "1"


async def resume_route(db, hospital_id):
    now = datetime.datetime.now(datetime.timezone.utc)
    lease = uuid.uuid4().hex
    h = await db.hospitals.find_one_and_update(
        {"_id":hospital_id,"$or":[{"route_lock":{"$exists":False}},{"route_until":{"$lt":now}}]},
        {"$set":{"route_lock":lease,"route_until":now+datetime.timedelta(minutes=3)}},return_document=True)
    if not h: return "processing"
    selector = {"_id":hospital_id,"route_lock":lease}
    async def checkpoint(field,value):
        await db.hospitals.update_one(selector,{"$set":{field:value}})
        h[field] = value
    stage = "linked_account_id"
    async def create_checkpoint(field,path,data):
        nonlocal stage
        stage = field
        # Persist the outstanding request before sending a non-idempotent create.
        await checkpoint("route_inflight",field)
        try:
            result = await route_request("POST",path,data)
            value = result.get("id") if isinstance(result,dict) else None
            prefix = {"linked_account_id":"acc_", "stakeholder_id":"sth_", "product_id":"(?:acc_prd_|prod_|pro_)"}[field]
            if not isinstance(value,str) or not re.fullmatch(prefix+r"[A-Za-z0-9]+",value):
                raise RouteError(502,"unavailable")
        except HTTPException as error:
            if error.status_code in (422,503):
                await db.hospitals.update_one(selector,{"$unset":{"route_inflight":""}})
                h.pop("route_inflight",None)
            raise
        await db.hospitals.update_one(selector,{"$set":{field:value},"$unset":{"route_inflight":""}})
        h.pop("route_inflight",None)
        h[field] = value
        return value
    try:
        if route_requires_approval() and h.get("approval_status") != "approved":
            if h.get("route_inflight") or h.get("route_status") == "provider_reconciliation_required":
                return "provider_reconciliation_required"
            return "clinic_approval_required"
        if h.get("route_inflight"):
            await checkpoint("route_status","provider_reconciliation_required")
            if not admin_route_diagnostic(h):
                await checkpoint("route_diagnostic",{"stage":h["route_inflight"],"reason":"uncertain"})
            return "provider_reconciliation_required"
        stored_error = h.get("route_diagnostic")
        if isinstance(stored_error,dict) and stored_error.get("reason") == "duplicate_email" and not h.get("linked_account_id"):
            return "provider_reconciliation_required"
        if not h.get("route_consent"):
            if not h.get("bank_submitted"):
                await db.hospitals.update_one(selector,{"$set":{
                    "route_status":"consent_required",
                    "route_diagnostic":{"stage":"linked_account_id","reason":"consent_required"},
                }})
            return "consent_required"
        account = h.get("linked_account_id")
        if not account:
            line2 = str(h.get("address_line2") or "").strip()
            if not line2:
                await db.hospitals.update_one(selector,{"$set":{
                    "route_status":"address_line2_required",
                    "route_diagnostic":{"stage":"linked_account_id","reason":"address_line2_required"},
                }})
                return "address_line2_required"
            address = {"street1":h["location"],"street2":line2,"city":h["city"],"state":h["state"],"postal_code":h["postal_code"],"country":"IN"}
            # reference_id is optional and Razorpay gates it per merchant.
            # Keep the internal hospital identifier only in our Mongo checkpoint.
            account = await create_checkpoint("linked_account_id","accounts",{**({"legal_info":{"pan":h["business_pan"],"gst":h["gst"]}} if h.get("business_pan") else {}),"type":"route","email":h["email"],"phone":h["mobile"],"legal_business_name":h["name"],"contact_name":h["contact_name"],"business_type":h["business_type"],"profile":{"category":"healthcare","subcategory":"clinic","addresses":{"registered":address}}})
        base = "accounts/"+account
        if not h.get("stakeholder_id"):
            await create_checkpoint("stakeholder_id",base+"/stakeholders",{"name":h["contact_name"],"email":h["email"],**({"kyc":{"pan":h["owner_pan"]}} if h.get("owner_pan") else {})})
        if not h.get("product_id"):
            await create_checkpoint("product_id",base+"/products",{"product_name":"route","tnc_accepted":True})
        if not h.get("bank_submitted"):
            stage = "bank_details"
            await route_request("PATCH",base+"/products/"+h["product_id"],{"settlements":{"account_number":h["bank_account"],"ifsc_code":h["bank_ifsc"],"beneficiary_name":h["bank_holder"]},"tnc_accepted":True})
            await db.hospitals.update_one(selector,{"$set":{"bank_submitted":True},"$unset":{"bank_account":"","bank_holder":"","bank_ifsc":"","business_pan":"","gst":"","owner_pan":""}})
        stage = "activation"
        return await activation(db,h)
    except (HTTPException,KeyError) as error:
        reason = error.reason if isinstance(error,RouteError) else (
            "missing_details" if isinstance(error,KeyError) else
            "rejected" if error.status_code == 422 else "unavailable"
        )
        ambiguous = bool(h.get("route_inflight"))
        if ambiguous:
            reason = "uncertain"
        reconcile = ambiguous or (stage == "linked_account_id" and reason == "duplicate_email")
        state = "provider_reconciliation_required" if reconcile else "requires_review"
        await db.hospitals.update_one(selector,{"$set":{"route_status":state,"route_diagnostic":{
            "stage":stage, "reason":reason, "provider_status":getattr(error,"provider_status",None),
            "field":getattr(error,"field",None),
        }}})
        return state
    finally:
        await db.hospitals.update_one(selector,{"$unset":{"route_lock":"","route_until":""}})
