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
    import subprocess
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
