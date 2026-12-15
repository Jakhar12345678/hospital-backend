#!/usr/bin/env bash
set -euo pipefail
umask 077
base='https://raw.githubusercontent.com/Jakhar12345678/hospital-backend/0061aa49b4c97de734c93229b70afcdb970d392d'
python='/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin/python'
[[ -x "$python" ]] || { echo "AWS QA: existing Zivo runtime not found"; exit 1; }
qa="$(mktemp -d)"
trap 'rm -rf -- "$qa"' EXIT
cd "$qa"
mkdir public deps
fetch() {
    curl -fsS --retry 1 --max-time 25 "$base/$1" -o "$1"
    [[ "$(git hash-object "$1")" = "$2" ]] || { echo "AWS QA: source verification failed"; exit 1; }
}
fetch main.py 33a5667ec659aa8ebf70a4bc1389669ebf01a470
fetch payments.py ac461cb38ef1f6756e59e86777cf9096fbae3524
fetch admin.html 66372787e9125cb3947e17787a013f9bfb36088d
fetch public/index.html 5cff52ae26cbd21ab536b54a3dfceae12f773f33
fetch public/zivo_logo.png a1a549fa5f5263a2b426e4057cf84ebc046ad901
# No credentials, production env, or provider connections are used.
env -i HOME="$qa" PATH=/usr/bin:/bin PIP_CONFIG_FILE=/dev/null "$python" -m pip install --quiet --no-cache-dir --disable-pip-version-check \
    --only-binary=:all: --no-deps --target "$qa/deps" \
    'mongomock==4.3.0' 'mongomock-motor==0.0.36' 'sentinels==1.1.1' 'packaging==26.4' 'pytz==2025.2'
cat > 'verify.py' <<'ZIVO_QA_TEST_0'
import asyncio,datetime,json,hashlib,hmac,os
from unittest.mock import patch
for k in ('MONGO_URL','MONGO_URI','MONGODB_URI'):os.environ.pop(k,None)
import main,payments,httpx
from mongomock_motor import AsyncMongoMockClient
from fastapi.testclient import TestClient
from fastapi import HTTPException
from types import SimpleNamespace
class Session:
    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass
    async def with_transaction(self,fn):await fn(None)
async def session():return Session()
db=AsyncMongoMockClient().hospital_master_db
class DB:
    client=SimpleNamespace(start_session=session)
    def __getattr__(self,k):return getattr(db,k)
dbx=DB()
main.db=dbx
clock=[datetime.datetime(2026,12,14,7,tzinfo=main.ZoneInfo('Asia/Kolkata'))]
main.payment_india_now=lambda:clock[0]
payments.install(main.app,dbx,main.payment_today,main.payment_daily_key,main.payment_india_now)
api=TestClient(main.app)
calls=[];fail=[True];active=['under_review'];entities={};orders=[]
async def route(method,path,data=None):
    calls.append((method,path))
    if path=='accounts':return {'id':'acc_mock'}
    if path.endswith('/stakeholders'):
        if fail.pop() if fail else False:raise HTTPException(422,'fixture')
        return {'id':'sth_mock'}
    if path.endswith('/products'):return {'id':'prod_mock'}
    return {'activation_status':active[0]}
payments.route_request=route
class Gateway:
    def __init__(self,**kwargs):pass
    async def __aenter__(self):return self
    async def __aexit__(self,*a):pass
    async def request(self,method,url,json=None):
        if url.endswith('/orders'):
            orders.append(json);return httpx.Response(200,json={'id':'order_'+str(len(orders))})
        return httpx.Response(200,json=entities[url.split('/')[-1]])
def check(method,path,code=200,**kw):
    r=api.request(method,path,**kw)
    assert r.status_code==code,(path,r.status_code,r.text[:150]);return r
os.environ.update(ZIVO_ADMIN_PASSWORD='fixture-admin',RAZORPAY_KEY_ID='fixture',RAZORPAY_KEY_SECRET='fixture',RAZORPAY_WEBHOOK_SECRET='fixture-hook')
admin={'X-Admin-Password':'fixture-admin'};pin={'X-Hospital-Pin':'fixture-pin'}
h=dict(city='fixturecity',name='Fixture Hospital',password='fixture-pin',email='unit@example.invalid',contact_name='Fixture',business_type='partnership',business_pan='fixture-pan',gst='fixture-gst',location='Fixture street',address_line2='Fixture locality',postal_code='000000',state='Rajasthan',bank_account='fixture',bank_ifsc='fixture',bank_holder='fixture',route_consent=True,mobile='fictional')
hid=check('POST','/api/hospital/register',json=h).json()['id']
def decide(action):return check('POST',f'/api/admin/hospitals/{hid}/{action}',headers=admin)
assert decide('retry').json()['route_status']=='under_review' and calls.count(('POST','accounts'))==1
decide('rejected');decide('approved')
loc=dict(city=h['city'],hospital_name=h['name'])
doc=dict(**loc,name='Fixture Doctor',doctor_pin='fixture-doc',speciality='Fixture',opd_fees=175,opd_timing={'monday':'09:00 - 18:00'})
check('POST','/api/doctor/add',headers=pin,json=doc)
qs=dict(**loc,doctor_name=doc['name'])
patient=dict(**qs,patient_name='Fixture patient',mobile='fixture-a')
check('POST','/api/v2/payment/start',409,json=patient)
active[0]='activated'
check('POST','/api/appointment/book',headers=pin,json=dict(patient,status='Paid'))
did=check('GET','/api/doctors',params=loc).json()[0]['id']
doc['opd_fees']=375
check('PUT','/api/doctor/update/'+did,403,json=doc)
check('PUT','/api/doctor/update/'+did,headers=pin,json=doc)
patient['mobile']='fixture-b'
with patch.object(payments.httpx,'AsyncClient',Gateway):
    q=check('POST','/api/v2/payment/start',json=patient).json()
    assert q['total']==37500 and q['zivo_fee']==0 and orders[-1]['transfers'][0]['amount']==37500
    check('PUT','/api/admin/fee',403,json={'paise':100})
    check('PUT','/api/admin/fee',headers=admin,json={'paise':100})
    assert check('POST','/api/v2/payment/start',json=dict(patient,mobile='fixture-c')).json()['total']==37600
    entity=dict(id='pay_fixture',status='captured',order_id=q['order_id'],currency='INR',amount=q['total'])
    entities['pay_fixture']=entity
    def hook(kind,entity,code=200,signature=True):
        body=json.dumps({'event':kind,'payload':{'payment':{'entity':entity}}}).encode()
        sig=hmac.new(b'fixture-hook',body,hashlib.sha256).hexdigest() if signature else 'bad'
        return check('POST','/api/v2/payment/webhook',code,content=body,headers={'X-Razorpay-Signature':sig})
    hook('payment.captured',entity,401,False);hook('payment.failed',entity)
    for key,value in [('currency','USD'),('amount',1)]:hook('payment.captured',dict(entity,**{key:value}),409)
    hook('payment.captured',entity);hook('payment.captured',entity)
r=check('POST','/api/reception/load',json=dict(qs,password='fixture-pin')).json()
assert r['doctor_fees']==375 and [p['opd_fees'] for p in r['tokens']]==[175,375]
entities['?expand[]=transfers']={'transfers':{'items':[{'id':'tr_fixture','amount':37500,'currency':'INR','recipient':'acc_mock','settlement_status':'settled'}]}}
with patch.object(payments.httpx,'AsyncClient',Gateway):
    status=check('GET','/api/v2/payment/status/'+q['reference']).json(); assert status['token_no']==2 and status['settlement_status']=='settled'
assert len(check('POST','/api/doctor/queue',headers={'X-Doctor-Pin':'fixture-doc'},json=qs).json()['tokens'])==2
for n in [1,2,2]:assert check('POST','/api/reception/action',headers=pin,json=dict(qs,action='next')).json()['live_ongoing']==n
asyncio.run(db.appointments.insert_one(dict(qs,status='Paid',booking_date=main.payment_today(),token_no=3)))
params=dict(qs,month='2026-12')
summary=check('GET','/api/reports/ledger/data',params=params,headers=pin).json()['summary']
assert summary['recorded_paid_fees']==550 and summary['paid_fees_missing']==1
for path,params2,headers in [('/api/reports/ledger/pdf',params,pin),('/api/patient/download-slip',{'mobile':'fixture-b'}, {'X-Zivo-Checkout':q['reference']})]:
    r=check('GET',path,params=params2,headers=headers);assert r.content.startswith(b'%PDF-')
    import subprocess,shutil
    if shutil.which('pdftotext'):
        content=subprocess.check_output(['pdftotext','-','-'],input=r.content).decode(); assert ('550.00' in content and 'Not recorded' in content) if 'ledger' in path else 'INR 375' in content
clock[0]=clock[0].replace(hour=19)
check('POST','/api/v2/payment/start',400,json=dict(patient,mobile='fixture-late'))
clock[0]+=datetime.timedelta(hours=5)
assert not check('POST','/api/reception/load',json=dict(qs,password='fixture-pin')).json()['tokens']
asyncio.run(db.hospitals.insert_one({'name':'Legacy fixture','city':'old city'}))
assert check('GET','/api/meta/cities',params={'state':'Rajasthan'}).json()==['Fixturecity']
assert 'Old city' in check('GET','/api/meta/cities').json()
for path in ['/','/admin.html','/public/zivo_logo.png']:check('GET',path)
decide('suspended');assert check('GET','/api/hospitals',params=loc).json()==[]
print('PASS: registration checkpoint and retry; approval and suspension; activation gate; hospital PIN fee edit 175 to 375; receipt snapshot; paid capture matching, signature, failure and duplicate; split and admin fee; reception and doctor queue; final token; missing historical fee; PDF downloads; IST rollover; state and legacy cities; web and admin page responses.')
ZIVO_QA_TEST_0
cat > 'verify_five.py' <<'ZIVO_QA_TEST_1'
import os,datetime,json,hashlib,hmac
from unittest.mock import patch
from verify import check,decide,patient,orders,payments,Gateway,entities,doc,did,admin,pin,clock,hid,qs
clock[0]=datetime.datetime(2026,12,14,10,tzinfo=clock[0].tzinfo)
decide('approved')
doc['opd_fees']=20
check('PUT','/api/doctor/update/'+did,headers=pin,json=doc)
os.environ.update(ZIVO_BOOKING_FEE_CLINIC_IDS=hid,ZIVO_GATEWAY_RATE='.0236',ZIVO_ROUTE_FEE_RATE='.00295')
p=check('GET','/api/v2/payment/quote',params=qs).json()
assert (p['hospital_fee'],p['zivo_fee'],p['amount'],p['gateway_fee'],p['route_fee'])==(2000,100,2100,0,0),p
body=dict(patient,mobile='five-percent-fixture')
headers={'Idempotency-Key':'quote-five','X-Zivo-Accepted-Price':p['price_key']}
with patch.object(payments.httpx,'AsyncClient',Gateway):
    before=len(orders)
    check('POST','/api/v2/payment/start',409,json=body)
    check('POST','/api/v2/payment/start',409,json=body,headers={**headers,'X-Zivo-Accepted-Price':'booking-v1:2000:100:2157'})
    assert len(orders)==before
    q=check('POST','/api/v2/payment/start',json=body,headers=headers).json()
    assert q['total']==2100 and orders[-1]['transfers'][0]['amount']==2000
    assert check('POST','/api/v2/payment/start',json=body,headers=headers).json()['order_id']==q['order_id']
    assert len(orders)==before+1
    item=dict(id='pay_five_mock',status='captured',order_id=q['order_id'],amount=2100,currency='INR')
    entities[item['id']]=item
    event=json.dumps({'event':'payment.captured','payload':{'payment':{'entity':item}}}).encode()
    sig=hmac.new(b'fixture-hook',event,hashlib.sha256).hexdigest()
    for _ in range(2):check('POST','/api/v2/payment/webhook',content=event,headers={'X-Razorpay-Signature':sig})
    out=check('GET','/api/v2/payment/status/'+q['reference']).json()['ticket']
    assert out['opd_fees']==20 and out['booking_fee_paise']==100 and out['paid_total_paise']==2100
doc['opd_fees']=31
check('PUT','/api/doctor/update/'+did,headers=pin,json=doc)
assert check('GET','/api/v2/payment/quote',params=qs).json()['amount']==3255
check('POST','/api/v2/payment/start',409,json=dict(body,mobile='another-fixture'),headers=headers)
print('PASS: quote before payment, stale/missing acceptance refused, ₹21 order/₹20 transfer, single token, fee snapshot and variable 5%.')
ZIVO_QA_TEST_1
cat > 'verify_release_merge.py' <<'ZIVO_QA_TEST_2'
import os,subprocess,asyncio,shutil
from verify_five import check,doc,did,pin,admin,payments
from verify import db,h
intent=asyncio.run(db.payment_intents.find_one({'payment_id':'pay_five_mock'}))
ticket=asyncio.run(db.appointments.find_one({'payment_id':'pay_five_mock'}))
pdf=check('GET','/api/patient/download-slip',params={'mobile':ticket['mobile']},headers={'X-Zivo-Checkout':intent['_id']})
assert pdf.content.startswith(b'%PDF-')
if shutil.which('pdftotext'):
    receipt=subprocess.check_output(['pdftotext','-','-'],input=pdf.content).decode()
    assert 'Zivo booking fee' in receipt and 'INR 21.00' in receipt and 'INR 1.00' in receipt
check('POST','/api/doctor/add',409,headers=pin,json=dict(doc,name=' fixture DOCTOR '))
os.environ['ZIVO_ROUTE_REQUIRE_CLINIC_APPROVAL']='1'
calls=[]
async def route(method,path,data=None):
    calls.append((method,path,data))
    if path=='accounts':return {'id':'acc_gated'}
    if path.endswith('/stakeholders'):return {'id':'sth_gated'}
    if path.endswith('/products') and method=='POST':return {'id':'prod_gated'}
    return {'activation_status':'activated'}
payments.route_request=route
profile=dict(h,name='New Clinic Fixture',email='new@example.invalid',mobile='0000',address_line2='Original locality')
registered=check('POST','/api/hospital/register',json=profile).json()
assert registered['route_status']=='clinic_approval_required' and not calls
pk=registered['id']
check('PUT','/api/hospital/update/'+pk,headers=pin,json={'address_line2':'  Revised locality  '})
saved=check('GET','/api/hospital/edit-profile',headers=pin,params={'city':profile['city'],'name':profile['name']}).json()
assert saved['address_line2']=='Revised locality'
check('POST',f'/api/admin/hospitals/{pk}/retry',headers=admin)
assert not calls
check('POST',f'/api/admin/hospitals/{pk}/approved',headers=admin)
assert calls[0][2]['profile']['addresses']['registered']['street2']=='Revised locality'
check('POST',f'/api/admin/hospitals/{pk}/approved',headers=admin)
assert sum(path=='accounts' for _,path,_ in calls)==1
print('PASS integration: registration and edit line 2, no early Route call, provider gets updated address once, duplicate doctor refused, itemized PDF.')
ZIVO_QA_TEST_2
env -i HOME="$qa" PATH=/usr/bin:/bin PYTHONPATH="$qa/deps" "$python" verify_release_merge.py
echo "Zivo AWS QA PASS: synthetic data only; no public service or payment changed."
