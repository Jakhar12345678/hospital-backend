"""Test-mode payment links. No production credentials or automatic settlement."""
import os, hmac, hashlib, json, uuid, datetime
from decimal import Decimal, ROUND_CEILING
import httpx
from fastapi import HTTPException, Request


def install(app, db, today, daily_key, india_now):
    async def gateway(method, path, data=None):
        key = os.getenv('RAZORPAY_KEY_ID', '')
        secret = os.getenv('RAZORPAY_KEY_SECRET', '')
        if not key or not secret:
            raise HTTPException(503, 'Configure Razorpay credentials')
        async with httpx.AsyncClient(timeout=20, auth=(key, secret)) as c:
            r = await c.request(method, 'https://api.razorpay.com/v1/' + path, json=data)
        if r.status_code >= 400:
            raise HTTPException(502, 'Payment gateway request failed; check dashboard before retrying')
        return r.json()

    @app.post('/api/v2/payment/start')
    async def start(request: Request):
        p = await request.json()
        fields = ('city','hospital_name','doctor_name','patient_name','mobile','age','gender','address')
        p = {k:p.get(k,'') for k in fields}
        if not all(isinstance(p[k],str) and p[k].strip() for k in fields[:5]):
            raise HTTPException(400,'Missing booking details')
        p['city'] = p['city'].strip().lower()
        q = {k:p[k] for k in ('city','hospital_name','doctor_name','mobile')}
        q['booking_date'] = today()
        if await db.appointments.find_one(q):
            raise HTTPException(409,'Booking already exists')
        hospital = await db.hospitals.find_one({'city':p['city'],'name':p['hospital_name'],'approval_status':{'$nin':['pending','rejected']}})
        if not hospital or not hospital.get('linked_account_id'): raise HTTPException(409,'Hospital payment account not ready')
        doctor = await db.doctors.find_one({'city':p['city'],'hospital_name':p['hospital_name'],'name':p['doctor_name']})
        if not doctor or 'opd_fees' not in doctor:
            raise HTTPException(400,'Doctor fee must be configured')
        import re
        timing = str((doctor.get('opd_timing') or {}).get(india_now().strftime('%A').lower(),'Closed'))
        end = re.split(r'\s*[-–—]\s*',timing)[-1].strip().upper()
        closing = None
        for fmt in ('%I:%M %p','%I %p','%H:%M','%I:%M%p'):
            try:
                closing = datetime.datetime.strptime(end,fmt).time(); break
            except ValueError: pass
        if closing is None or india_now().time() >= closing or doctor.get('is_available') is False:
            raise HTTPException(400,'OPD booking closed')
        fee = int(Decimal(str(doctor['opd_fees']))*100)
        platform = int(os.getenv('ZIVO_FEE_PAISE','0'))
        rate = Decimal(os.getenv('ZIVO_GATEWAY_RATE','0'))
        if fee <= 0 or platform < 0 or not 0 <= rate < 1:
            raise HTTPException(400,'Invalid fee configuration')
        total = int((Decimal(fee+platform)/(1-rate)).to_integral_value(rounding=ROUND_CEILING))
        ref = uuid.uuid4().hex
        await db.payment_intents.insert_one({'_id':ref,'patient':p,'date':today(),'amount':total,'hospital_fee':fee,'zivo_fee':platform,'state':'creating','linked_account_id':hospital['linked_account_id']})
        link = await gateway('POST','payment_links',{'amount':total,'currency':'INR','accept_partial':False,'reference_id':ref,'description':'Zivo OPD booking','notify':{'sms':False,'email':False}})
        await db.payment_intents.update_one({'_id':ref},{'$set':{'link_id':link['id'],'state':'pending'}})
        return {'reference':ref,'url':link['short_url'],'hospital_fee':fee,'zivo_fee':platform,'gateway_fee':total-fee-platform,'total':total}

    @app.post('/api/v2/payment/webhook')
    async def webhook(request: Request):
        raw = await request.body(); secret = os.getenv('RAZORPAY_WEBHOOK_SECRET','')
        sig = request.headers.get('X-Razorpay-Signature','')
        if not secret or not hmac.compare_digest(hmac.new(secret.encode(),raw,hashlib.sha256).hexdigest(),sig):
            raise HTTPException(401,'Invalid webhook signature')
        event = json.loads(raw)
        if event.get('event') != 'payment_link.paid': return {'ok':True}
        link = event['payload']['payment_link']['entity']; payment = event['payload']['payment']['entity']
        intent = await db.payment_intents.find_one({'_id':link.get('reference_id'),'link_id':link['id']})
        if not intent: raise HTTPException(409,'Unknown payment link')
        verified = await gateway('GET','payments/'+payment['id'])
        if verified.get('status') != 'captured' or verified.get('amount') != intent['amount'] or verified.get('currency') != 'INR':
            raise HTTPException(409,'Payment not verified')
        async def commit(session):
            fresh = await db.payment_intents.find_one({'_id':intent['_id']},session=session)
            if fresh['state'] in ('confirmed','review'): return
            p = dict(fresh['patient']); q = {k:p[k] for k in ('city','hospital_name','doctor_name','mobile')}; q['booking_date']=fresh['date']
            if fresh['date'] != today() or await db.appointments.find_one(q,session=session):
                await db.payment_intents.update_one({'_id':fresh['_id']},{'$set':{'state':'review','payment_id':payment['id']}},session=session); return
            key = daily_key(p['city'],p['hospital_name'],p['doctor_name'])
            counter = await db.counters.find_one_and_update({'id':key},{'$inc':{'seq':1}},upsert=True,return_document=True,session=session)
            p.update(status='Paid',token_no=counter['seq'],booking_date=fresh['date'],month_year=fresh['date'][:7],created_at=india_now().isoformat(),payment_id=payment['id'])
            await db.appointments.insert_one(p,session=session)
            await db.payment_intents.update_one({'_id':fresh['_id']},{'$set':{'state':'confirmed','token_no':p['token_no'],'payment_id':payment['id']}},session=session)
        async with await db.client.start_session() as session:
            await session.with_transaction(commit)
        return {'ok':True}

    @app.get('/api/v2/payment/status/{reference}')
    async def status(reference: str):
        p = await db.payment_intents.find_one({'_id':reference})
        if not p: raise HTTPException(404,'Unknown payment')
        return {'state':p['state'],'token_no':p.get('token_no')}


async def onboard(h,bank):
    key=os.getenv('RAZORPAY_KEY_ID',''); secret=os.getenv('RAZORPAY_KEY_SECRET','')
    if not key or not secret: raise HTTPException(503,'Razorpay credentials missing')
    async with httpx.AsyncClient(timeout=25,auth=(key,secret)) as c:
        r=await c.post('https://api.razorpay.com/v2/accounts',json={'type':'route','email':h['email'],'phone':h['mobile'],'legal_business_name':h['name'],'contact_name':h['contact_name']})
        if r.status_code>=400: raise HTTPException(502,'Razorpay onboarding rejected; additional business/KYC fields may be required')
        account=r.json()['id']
        r=await c.post(f'https://api.razorpay.com/v2/accounts/{account}/products',json={'product_name':'route','tnc_accepted':True})
        if r.status_code>=400: raise HTTPException(502,'Route product activation requires review in Razorpay dashboard')
        product=r.json()['id']
        r=await c.patch(f'https://api.razorpay.com/v2/accounts/{account}/products/{product}',json={'settlements':{'account_number':bank['bank_account'],'ifsc_code':bank['bank_ifsc'],'beneficiary_name':bank['bank_holder']}})
        if r.status_code>=400: raise HTTPException(502,'Bank verification requires review in Razorpay dashboard')
        return account
