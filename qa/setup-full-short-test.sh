#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && -t 0 ]] || { echo 'Use sudo in AWS Session Manager.'; exit 1; }
exec 9>/run/lock/zivo-full-native-test.lock
flock -n 9 || { echo "Another native sandbox setup is running."; exit 1; }
host=zivo-api.duckdns.org
site=/etc/nginx/sites-available/zivo-named-preview
port=8020
ref=cb092634bb54432dee1c2c9d5f26519983bf25a0
[[ $(readlink -f /etc/nginx/sites-enabled/zivo-named-preview) == "$site" && -f "$site" ]]
[[ -z $(ss -H -ltn "sport = :$port") ]] || { echo 'Native Test service is already running.'; exit 1; }
base=
for b in /opt/zivo-*/.venv/bin /opt/zivo-*/venv/bin /opt/zivo/venv/bin; do
  if [[ -x "$b/python" ]] && "$b/python" -c 'import fastapi, uvicorn, httpx, bson' >/dev/null 2>&1; then base="$b";break;fi
done
[[ -n "$base" ]] || { echo 'Zivo Python environment not found.'; exit 1; }
dir=$(mktemp -d /run/zivo-full-short-qa.XXXXXXXX)
chmod 0755 "$dir"
unit="zivo-full-short-qa-$(basename "$dir" | cut -d. -f2)"
orig="$dir/site.original"
next="$dir/site.candidate"
mode=$(stat -c %a "$site")
cp -p -- "$site" "$orig"; chmod 0600 "$orig"
passed=0; started=0; edited=0
cleanup() {
  result=$?
  if (( ! passed )); then
    if (( edited )); then
      install -m "$mode" "$orig" "$site"
      nginx -t >/dev/null 2>&1 && systemctl reload nginx || echo 'Confirm restored Nginx configuration.' >&2
    fi
    if (( started )); then systemctl stop "$unit" >/dev/null 2>&1 || true; fi
    rm -f -- "$dir/test.env" "$dir/gate"
  fi
  exit "$result"
}
trap cleanup EXIT
fetch(){
  curl --proto '=https' -fsS --max-time 25 "https://raw.githubusercontent.com/Jakhar12345678/hospital-backend/$ref/$1" -o "$dir/$1"
  [[ $(git hash-object "$dir/$1") == "$2" ]] || { echo "Source verification failed: $1."; exit 1; }
  chmod 0644 "$dir/$1"
}
fetch payments.py 76de21d6ea895fb1469ac067d67900377284aae0
cat >"$dir/native_full_test_runtime.py" <<'PY_SHORT_RUNTIME'
"""Entirely isolated Test Mode entry points for the full Android QA build."""
import asyncio
import hashlib
import hmac
import re
import time
from collections import deque
import os
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from bson import ObjectId
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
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
    attempts=deque()
    async def short_code_app(scope, receive, send):
        if scope["type"]=="http" and scope["method"]=="POST" and scope["path"]==PREFIX+"/api/v2/payment/start":
            tick=time.monotonic()
            while attempts and tick-attempts[0]>=60:
                attempts.popleft()
            def rejected(status,detail):
                headers={"Cache-Control":"no-store"}
                if (b"origin",b"https://appassets.androidplatform.net") in scope["headers"]:
                    headers["Access-Control-Allow-Origin"]="https://appassets.androidplatform.net"
                return JSONResponse({"detail":detail},status_code=status,headers=headers)
            if len(attempts)>=12:
                return await rejected(429,"Wait a minute before trying the Test code again")(scope,receive,send)
            code=[v for k,v in scope["headers"] if k.lower()==b"x-zivo-native-qa"]
            inner_gate=(hashlib.sha256(b"zivo-fullqa:code:"+code[0]).hexdigest().encode("ascii")
                        if len(code)==1 and re.fullmatch(rb"[0-9]{12}",code[0]) else b"")
            if not inner_gate or not hmac.compare_digest(hashlib.sha256(inner_gate).hexdigest(),config[1]):
                attempts.append(tick)
                return await rejected(404,"Test access unavailable")(scope,receive,send)
            scope=dict(scope,headers=[(k,v) for k,v in scope["headers"] if k.lower()!=b"x-zivo-native-qa"]
                        +[(b"x-zivo-native-qa",inner_gate)])
        return await app(scope,receive,send)

    return short_code_app
PY_SHORT_RUNTIME
chmod 0644 "$dir/native_full_test_runtime.py"
vendor=
for candidate in /run/zivo-full-native-qa.*/vendor /run/zivo-android-qa.*/vendor /opt/zivo-*/vendor /opt/zivo-*/.testlibs /opt/zivo-*/qa/vendor; do
  if [[ -d "$candidate/mongomock_motor" ]];then vendor="$candidate";break;fi
done
if [[ -z "$vendor" ]]; then
   vendor="$dir/vendor"
   "$base/python" -m pip --disable-pip-version-check --no-input --quiet --target "$vendor" --no-deps \
     mongomock-motor==0.0.36 mongomock==4.3.0 sentinels==1.1.1 packaging==25.0 pytz==2025.2
   chmod -R a+rX "$vendor"
fi
python3 - "$orig" "$next" "$port" <<'PY'
from pathlib import Path
import sys
src,out,port=sys.argv[1:]
text=Path(src).read_text()
mark='    location = /zivo-api-check {'
block=f"""    location ^~ /zivo-full-qa/ {{
        access_log off;
        client_max_body_size 256k;
        proxy_set_header Host $host;
        proxy_set_header Authorization $http_authorization;
        proxy_connect_timeout 3s;
        proxy_read_timeout 30s;
        proxy_pass http://127.0.0.1:{port};
    }}
"""
previous=block.replace(f"127.0.0.1:{port}","127.0.0.1:8019")
if text.count(mark)!=1 or text.count(previous)!=1 or block in text:
    raise SystemExit("Original native Test route not found exactly once; no changes made.")
Path(out).write_text(text.replace(previous,block))
PY
python3 - "$dir" <<'PY'
import hashlib,os,re,secrets,stat,subprocess,sys
from pathlib import Path
dest=Path(sys.argv[1])
required={
    "RAZORPAY_KEY_ID":r"rzp_test_[A-Za-z0-9]{6,64}",
    "RAZORPAY_KEY_SECRET":r"[A-Za-z0-9]{8,100}",
    "RAZORPAY_WEBHOOK_SECRET":r"[A-Za-z0-9]{16,100}",
    "ZIVO_NATIVE_QA_TEST_RECIPIENT":r"acc_[A-Za-z0-9]{8,64}",
}
source=[]
for env in Path("/run").glob("zivo-full-native-qa.*/test.env"):
    try:
        fd=os.open(env,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,"r",encoding="ascii") as f:
            st=os.fstat(f.fileno())
            if st.st_uid!=0 or not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077: continue
            suffix=env.parent.name.split(".",1)[1]
            if not re.fullmatch(r"[A-Za-z0-9]{8}",suffix): continue
            if subprocess.run(["systemctl","is-active","--quiet",f"zivo-full-native-qa-{suffix}"]).returncode:continue
            data=dict(line.strip().split("=",1) for line in f if "=" in line)
            if data.get("ZIVO_NATIVE_CHECKOUT_MODE")=="test" and all(re.fullmatch(pattern,data.get(key,"")) for key,pattern in required.items()):
                source.append({key:data[key] for key in required})
    except (OSError,ValueError):
        continue
if len(source)!=1:raise SystemExit("No single active full Test configuration found. No settings changed.")
vals=source[0]
code=''.join(str(secrets.randbelow(10)) for _ in range(12))
internal=hashlib.sha256(("zivo-fullqa:code:"+code).encode("ascii")).hexdigest()
vals.update(ZIVO_NATIVE_CHECKOUT_MODE="test",ZIVO_NATIVE_QA_GATE_DIGEST=hashlib.sha256(internal.encode("ascii")).hexdigest(),
            ZIVO_NATIVE_QA_SIGNING_SECRET=secrets.token_hex(32))
for path,value in ((dest/"test.env",''.join(f'{k}={v}\n' for k,v in vals.items())),
                   (dest/"gate","-".join(code[i:i+4] for i in range(0,12,4)))):
    with path.open("x",encoding="ascii") as f:f.write(value)
PY
systemd-run --quiet --unit="$unit" -p DynamicUser=yes -p NoNewPrivileges=yes \
  -p ProtectSystem=strict -p PrivateTmp=yes -p RuntimeMaxSec=1h \
  -p "EnvironmentFile=$dir/test.env" -p "ExecStopPost=+/usr/bin/rm -f -- $dir/test.env" \
  -p "Environment=PYTHONPATH=$dir:$vendor PYTHONDONTWRITEBYTECODE=1" \
  "$base/python" -m uvicorn native_full_test_runtime:factory --factory --host 127.0.0.1 --port "$port" --no-access-log --log-level warning
started=1
api=/zivo-full-qa/api
for _ in {1..15};do
  if curl --noproxy '*' -fsS --max-time 3 "http://127.0.0.1:$port$api/health" 2>/dev/null | grep -q '"mode":"test"'; then break;fi
  sleep 1
done
curl --noproxy '*' -fsS --max-time 5 "http://127.0.0.1:$port$api/health" | grep -q '"mode":"test"'
if ! cmp -s "$site" "$next"; then
  cmp -s "$orig" "$site" || { echo 'Nginx changed since preflight; stopped.'; exit 1; }
  edited=1; install -m "$mode" "$next" "$site"; nginx -t; systemctl reload nginx
fi
live_url="https://$host$api"
probe=(--noproxy '*' --connect-to "$host:443:127.0.0.1:443" --max-time 5)
for _ in {1..15};do
  if curl "${probe[@]}" -fsS "$live_url/health" 2>/dev/null | grep -q '"mode":"test"'; then break;fi
  sleep 1
done
curl "${probe[@]}" -fsS "$live_url/health" | grep -q '"mode":"test"'
for item in 'v2/payment/start 404' 'v2/payment/native-checkout/claim 404' 'v2/payment/webhook 401'; do
  read -r path expected <<<"$item"
  [[ $(curl "${probe[@]}" -sS -o /dev/null -w '%{http_code}' --data '{}' -H 'Content-Type: application/json' "$live_url/$path") == "$expected" ]]
done
passed=1
echo 'SHORT TEST CODE READY | EXISTING TEST WEBHOOK KEPT | LIVE UNCHANGED'
echo "No dashboard change is needed."
printf 'Enter only in Zivo Full QA, never send in chat: %s\n' "$(cat -- "$dir/gate")"
rm -f -- "$dir/gate"
