#!/usr/bin/env bash
# Separate synthetic test harness. Never load the live Zivo unit or its config.
set -Eeuo pipefail
die(){ echo "Sandbox setup stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "run with sudo"
host=zivo-api.duckdns.org
ip=54.66.118.62
rev=0061aa49b4c97de734c93229b70afcdb970d392d
base=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin
site=/etc/nginx/sites-available/zivo-named-preview
link=/etc/nginx/sites-enabled/zivo-named-preview
unit=zivo-android-checkout-qa.service
qa=/opt/zivo-android-checkout-qa
[[ ! -e "$qa" && ! -L "$qa" ]] || die "an existing sandbox needs review; no reset was made"
[[ -f "$site" && ! -L "$site" && -L "$link" && $(readlink "$link") == "$site" ]] || die "unexpected named site"
[[ -x "$base/python" && -z $(ss -H -lnt 'sport = :8015') ]] || die "Python missing or sandbox port occupied"
app="$qa/app"
tmp=$(mktemp -d)
made=0; running=0; changed=0
cleanup(){
  local ret=$?
  if ((ret && changed)); then install -m 0644 "$tmp/original" "$site"; nginx -t && systemctl reload nginx || true; fi
  if ((ret && running)); then systemctl stop "$unit" || true; fi
  if ((ret && made)); then
    if [[ "$qa" == /opt/zivo-android-checkout-qa && -d "$qa" && ! -L "$qa" ]]; then rm -rf -- "$qa"; fi
    echo "Sandbox stopped; Live settings unchanged." >&2
  fi
  rm -f -- "$tmp/original" "$tmp/new"
  rmdir "$tmp"
}
trap cleanup EXIT
cp -- "$site" "$tmp/original"
python3 - "$tmp/original" "$tmp/new" <<'PY'
from pathlib import Path
import sys
s=Path(sys.argv[1]).read_text()
mark='    location = /zivo-api-check {'
if s.count(mark)!=1 or "/zivo-android-qa" in s:
    raise SystemExit("Unexpected named Nginx site; no changes made.")
extra='''    location = /zivo-android-qa-webhook {
        limit_except POST { deny all; }
        client_max_body_size 256k;
        access_log off;
        proxy_pass http://127.0.0.1:8015/zivo-android-qa-webhook;
    }
    location ^~ /zivo-android-qa/ {
        client_max_body_size 8k;
        access_log off;
        proxy_pass http://127.0.0.1:8015;
    }
'''
Path(sys.argv[2]).write_text(s.replace(mark,extra+mark))
PY
install -d -m 0755 "$qa"
made=1
install -d -m 0755 "$app"
fetch() {
    curl -fsS --max-time 25 "https://raw.githubusercontent.com/Jakhar12345678/hospital-backend/$rev/$1" -o "$app/$1"
    [[ "$(git hash-object "$app/$1")" == "$2" ]] || die "pinned-source check failed"
}
fetch main.py 33a5667ec659aa8ebf70a4bc1389669ebf01a470
fetch payments.py ac461cb38ef1f6756e59e86777cf9096fbae3524
cat > "$qa/qa_app.py" <<'PY_HARNESS'
"""A disposable wrapper around Zivo checkout and capture handlers, Test keys only."""
import asyncio, hashlib, hmac, json, os, re, secrets
from contextlib import asynccontextmanager
from types import SimpleNamespace
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from mongomock_motor import AsyncMongoMockClient

# Never inherit any database setting. The synthetic DB is strictly process-local.
for key in ("MONGO_URL", "MONGO_URI", "MONGODB_URI"):
    os.environ.pop(key, None)
for key, expr in {
    "RAZORPAY_KEY_ID":r"rzp_test_[A-Za-z0-9]{5,100}",
    "RAZORPAY_KEY_SECRET":r"[A-Za-z0-9]{8,100}",
    "RAZORPAY_WEBHOOK_SECRET":r"[A-Za-z0-9]{16,100}",
    "ZIVO_SANDBOX_GATE":r"[a-f0-9]{40}",
    "ZIVO_TEST_LINKED_ACCOUNT":r"acc_[A-Za-z0-9]{8,40}",
}.items():
    if not re.fullmatch(expr, os.environ.get(key, "")):
        raise RuntimeError("Sandbox configuration invalid, stopping before provider calls")
os.environ.update(ZIVO_FEE_PAISE="100", ZIVO_GATEWAY_RATE="0")
import main, payments
InternalClient = httpx.AsyncClient
recipient = os.environ["ZIVO_TEST_LINKED_ACCOUNT"]
gate = os.environ["ZIVO_SANDBOX_GATE"]
fake = AsyncMongoMockClient()["zivo_synthetic_checkout"]
slot = dict(city="qa-city",hospital_name="Zivo Test Clinic",doctor_name="Test Doctor")
patient = dict(**slot,patient_name="Synthetic Patient",mobile="0000000000")
retry = secrets.token_hex(24)
ops = asyncio.Lock()
# Test callback outcomes and serialized duplicate handling; not real Mongo transactions.
class TestSession:
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def with_transaction(self,callback): return await callback(None)
async def open_session(): return TestSession()
class SyntheticDB:
    client = SimpleNamespace(start_session=open_session)
    def __getattr__(self,name): return getattr(fake,name)
db = SyntheticDB()
main.db = db
payments.install(main.app,db,main.payment_today,main.payment_daily_key,main.payment_india_now)
# This one fixture is already marked Activated in Razorpay Test Dashboard.
# No production or provider activation rules are changed.
async def fixture_route(method,path,payload=None):
    if method=="GET" and path==f"accounts/{recipient}/products/qa-product":
        return {"activation_status":"activated"}
    raise HTTPException(403,"Not supported in the isolated Test harness")
payments.route_request=fixture_route
@asynccontextmanager
async def lifespan(app):
    hospital = await db.hospitals.insert_one(dict(city=slot["city"],name=slot["hospital_name"],
                                     approval_status="approved",linked_account_id=recipient,product_id="qa-product"))
    os.environ["ZIVO_BOOKING_FEE_CLINIC_IDS"] = str(hospital.inserted_id)
    days=dict.fromkeys(("monday","tuesday","wednesday","thursday","friday","saturday","sunday"),"00:00 - 23:59")
    await db.doctors.insert_one(dict(city=slot["city"],hospital_name=slot["hospital_name"],
                                    name=slot["doctor_name"],opd_fees=20,opd_timing=days,is_available=True))
    yield
app=FastAPI(lifespan=lifespan,docs_url=None,openapi_url=None,redoc_url=None)
guard_headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer","X-Robots-Tag":"noindex, nofollow"}
def enforce(value):
    if not hmac.compare_digest(gate,value): raise HTTPException(404,"Not found")
async def inner(method,path,**kwargs):
    async with InternalClient(transport=httpx.ASGITransport(app=main.app),base_url="http://inside") as c:
        return await c.request(method,path,**kwargs)

PAGE=r"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Zivo Test checkout</title>
<style>body{font:1rem/1.6 system-ui;color:#152743;background:#f3f6fb;margin:0}main{max-width:38rem;margin:2rem auto;padding:1.5rem;background:white;border-radius:1rem}button{padding:.75rem 1rem;color:white;background:#1749a1;border:0;border-radius:.5rem;font-size:1rem}button:disabled{opacity:.5}</style>
<main><h1>Zivo Test checkout</h1><p>Test Clinic · ₹20 OPD + ₹1 Zivo booking fee = ₹21 total. Synthetic booking only. Do not enter real payment or patient details.</p>
<button id="pay">Open Razorpay Test checkout</button><p id="result" role="status"></p></main>
<script src="https://checkout.razorpay.com/v1/checkout.js"></script><script>
const base=location.pathname.replace(/\/$/,'');const out=document.querySelector('#result'),button=document.querySelector('#pay');
let timer;
async function status(){try{const r=await fetch(base+'/status',{cache:'no-store'}),d=await r.json();if(!r.ok)throw Error();
if(d.state==='review'){out.textContent='Payment in review. Do not pay again.';clearInterval(timer);button.disabled=true;return;}
if(d.state==='confirmed'){out.textContent='Verified Test capture: Paid token #'+d.token_no+'; '+d.token_count+' matching token(s).';clearInterval(timer);button.disabled=true;}
else{out.textContent='Zivo status: '+d.state+'. A confirmed token requires the Razorpay Test webhook.';}}catch{out.textContent='Status unavailable. Do not pay again.';}}
button.onclick=async()=>{button.disabled=true;try{if(!window.Razorpay)throw Error();
const r=await fetch(base+'/start',{method:'POST'}),d=await r.json();if(!r.ok){out.textContent=d.detail || 'Test order unavailable';return;}
if(!String(d.key_id).startsWith('rzp_test_'))throw Error();
if(d.total!==2100 || d.hospital_fee!==2000 || d.zivo_fee!==100)throw Error("Unexpected quote");
const options={key:d.key_id,order_id:d.order_id,amount:d.total,currency:'INR',name:'Zivo Test',handler:status,modal:{ondismiss:status}};
if (/ZivoAndroidQa\/1/.test(navigator.userAgent)) options.webview_intent=true;
const checkout=new Razorpay(options);
checkout.open();clearInterval(timer);timer=setInterval(status,3500);}catch{out.textContent='Test checkout unavailable. Do not attempt another payment.';}};
</script></html>"""
@app.get("/zivo-android-qa/{access}")
async def page(access:str):
    enforce(access)
    return HTMLResponse(PAGE,headers=guard_headers)

@app.post("/zivo-android-qa/{access}/start")
async def start(access:str):
    enforce(access)
    async with ops:
        result=await inner("POST","/api/v2/payment/start",json=patient,headers={"Idempotency-Key":retry,"X-Zivo-Accepted-Price":"booking-v1:2000:100:2100"})
    return Response(content=result.content,status_code=result.status_code,media_type="application/json",headers=guard_headers)

@app.get("/zivo-android-qa/{access}/status")
async def status(access:str):
    enforce(access)
    record=await db.payment_intents.find_one({"retry_key":retry})
    if not record: return {"state":"not started","token_count":0}
    count=await db.appointments.count_documents({"payment_id":record["payment_id"]}) if record.get("payment_id") else 0
    return {"state":record["state"],"token_no":record.get("token_no"),"token_count":count}

@app.post("/zivo-android-qa-webhook")
async def webhook(request:Request):
    raw=await request.body()
    sig=request.headers.get("X-Razorpay-Signature","")
    expected=hmac.new(os.environ["RAZORPAY_WEBHOOK_SECRET"].encode(),raw,hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig,expected):
        raise HTTPException(401,"Invalid Test webhook signature")
    try:
        event=json.loads(raw)
        order_id=event["payload"]["payment"]["entity"].get("order_id")
    except (ValueError,KeyError,TypeError,AttributeError):
        return {"ok":True}
    async with ops:
        if not order_id or not await db.payment_intents.find_one({"retry_key":retry,"order_id":order_id}):
            return {"ok":True}
        result=await inner("POST","/api/v2/payment/webhook",content=raw,headers={"X-Razorpay-Signature":sig,"Content-Type":"application/json"})
    return Response(content=result.content,status_code=result.status_code,media_type="application/json")
PY_HARNESS
"$base/python" -m pip --disable-pip-version-check --no-input install --quiet --target "$qa/vendor" --no-deps   mongomock-motor==0.0.36 mongomock==4.3.0 sentinels==1.1.1 packaging==25.0 pytz==2025.2
chmod -R a+rX "$qa/vendor"
QA_CONFIG="$qa/config.env" python3 - <<'PY'
import base64,getpass,hmac,json,os,re,secrets,sys
from pathlib import Path
from urllib.error import HTTPError,URLError
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
fields=[
    ("RAZORPAY_KEY_ID","Razorpay TEST Key ID (hidden): ",r"rzp_test_[A-Za-z0-9]{5,100}"),
    ("RAZORPAY_KEY_SECRET","Razorpay TEST Key Secret (hidden): ",r"[A-Za-z0-9]{8,100}"),
    ("ZIVO_TEST_LINKED_ACCOUNT","Activated TEST acc_ ID (hidden): ",r"acc_[A-Za-z0-9]{8,40}"),
    ("RAZORPAY_WEBHOOK_SECRET","Choose a separate TEST webhook secret (16+ letters/digits, hidden): ",r"[A-Za-z0-9]{16,100}"),
]
vals={}
for env,prompt,rule in fields:
    for _ in range(3):
        value=getpass.getpass(prompt).strip()
        if re.fullmatch(rule,value):
            vals[env]=value
            break
        print(f"Invalid {env} format. Paste that one value only, not its label or a link.",file=sys.stderr)
    else:
        sys.exit("Invalid Test input; nothing was saved.")
live=Path("/etc/zivo/live-webhook.env")
if live.is_file() and hmac.compare_digest(live.read_text().strip().split("=",1)[-1].strip('"'),vals["RAZORPAY_WEBHOOK_SECRET"]):
    sys.exit("Use a distinct secret for Test Mode. Nothing was saved.")
auth=base64.b64encode((vals["RAZORPAY_KEY_ID"]+":"+vals["RAZORPAY_KEY_SECRET"]).encode()).decode()
req=Request("https://api.razorpay.com/v2/accounts/"+vals["ZIVO_TEST_LINKED_ACCOUNT"],headers={"Authorization":"Basic "+auth})
try:
    with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=15) as r:
        if json.loads(r.read(131072)).get("id")!=vals["ZIVO_TEST_LINKED_ACCOUNT"]:
            sys.exit("Test account lookup did not match.")
except HTTPError as e:
    sys.exit("Test account lookup returned HTTP %s; nothing was saved." % e.code)
except (URLError,ValueError,TimeoutError):
    sys.exit("Test account lookup unavailable; nothing was saved.")
vals["ZIVO_SANDBOX_GATE"]=secrets.token_hex(20)
fd=os.open(os.environ["QA_CONFIG"],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,"w",encoding="ascii") as f:
    for k,v in vals.items(): f.write(f"{k}={v}\n")
PY
gate=$(sed -n 's/^ZIVO_SANDBOX_GATE=//p' "$qa/config.env")
systemd-run --quiet --unit="$unit" -p User=ubuntu -p RuntimeMaxSec=3600 -p "EnvironmentFile=$qa/config.env" \
  -p "Environment=PYTHONPATH=$qa:$qa/vendor:$app" -p NoNewPrivileges=true -p PrivateTmp=true \
  "$base/uvicorn" qa_app:app --host 127.0.0.1 --port 8015 --no-access-log
running=1
up=0
for _ in {1..12}; do
  if curl --noproxy '*' -fsS --max-time 3 "http://127.0.0.1:8015/zivo-android-qa/$gate/status" 2>/dev/null | grep -q 'not started'; then up=1;break;fi
  sleep 1
done
((up)) || die "sandbox did not start; it did not use production"
install -m 0644 "$tmp/new" "$site"
changed=1
nginx -t
systemctl reload nginx
ok=0
for _ in {1..12}; do
  if curl --noproxy '*' --connect-to "$host:443:127.0.0.1:443" --max-time 6 -fsS "https://$host/zivo-android-qa/$gate/status" 2>/dev/null | grep -q 'not started'; then ok=1;break;fi
  sleep 1
done
((ok)) || die "sandbox HTTPS did not start"
# Keep keys root-only for service startup; remove from disk after service launch.
rm -f -- "$qa/config.env"
echo "Zivo sandbox ready. Private browser link (do not share): https://$host/zivo-android-qa/$gate"
echo "Separate Razorpay TEST dashboard webhook URL: https://$host/zivo-android-qa-webhook"
echo "Use the chosen TEST secret and payment.captured. Live webhook unchanged."
