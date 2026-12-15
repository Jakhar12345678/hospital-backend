#!/usr/bin/env bash
# One temporary, read-only-to-production Android Razorpay Test Mode service.
set -Eeuo pipefail
umask 077
[[ $EUID = 0 && -t 0 ]] || { echo "Run with sudo in AWS Session Manager."; exit 1; }
exec 9>/run/lock/zivo-android-pilot-qa.lock
flock -n 9 || { echo "Another sandbox setup is running."; exit 1; }
site=/etc/nginx/sites-available/zivo-named-preview
enabled=/etc/nginx/sites-enabled/zivo-named-preview
app=/opt/zivo-private-pilot-20261215
host=zivo-api.duckdns.org
port=8017
[[ $(readlink -f "$enabled") == "$site" && -f "$site" ]] || { echo "Unexpected Nginx site; stopped."; exit 1; }
for spec in 'pilot.py 0ec1309469e69a0da2d286bad0952d6c6ea458e6' 'pilot_runtime.py 677c5f38e91427cfc406ac3fdc4fa0b19d5ddb8c' 'payments.py 3090885b57dee51afdbb811de845b00fa2e0a71b' 'main.py 33a5667ec659aa8ebf70a4bc1389669ebf01a470'; do
  read -r file pin <<<"$spec"
  [[ -f "$app/$file" && $(git hash-object "$app/$file") == "$pin" ]] || { echo "Staged source check failed: $file"; exit 1; }
done
[[ -z $(ss -H -ltn "sport = :$port") ]] || { echo "Sandbox port is already occupied."; exit 1; }
base=
for candidate in "$app/.venv/bin" /opt/zivo-*/.venv/bin /opt/zivo-*/venv/bin /opt/zivo/venv/bin; do
  [[ -x "$candidate/python" ]] || continue
  if "$candidate/python" -c 'import fastapi, uvicorn, httpx, bson' >/dev/null 2>&1; then base=$candidate; break; fi
done
[[ -n $base ]] || { echo "Zivo Python environment not found; no changes made."; exit 1; }
tmp=$(mktemp -d /run/zivo-android-qa.XXXXXXXX)
unit="zivo-android-qa-$(basename "$tmp" | cut -d. -f2)"
mode=$(stat -c %a "$site")
orig="$tmp/nginx.original"
next="$tmp/nginx.candidate"
started=0; edited=0; ready=0
cleanup() {
  result=$?
  if (( ! ready )); then
    if (( edited )); then
      install -m "$mode" "$orig" "$site"
      nginx -t >/dev/null 2>&1 && systemctl reload nginx || echo "Check the restored Nginx site before proceeding." >&2
    fi
    if (( started )); then systemctl stop "$unit" >/dev/null 2>&1 || true; fi
    rm -f -- "$tmp/test.env" "$tmp/gate"
  fi
  exit "$result"
}
trap cleanup EXIT
chmod 0755 "$tmp"
cp -p -- "$site" "$orig"
chmod 0600 "$orig"
python3 - "$orig" "$next" "$port" <<'PY_NGINX'
import re,sys
from pathlib import Path
src,out,port=sys.argv[1:]
s=Path(src).read_text()
anchor='    location = /zivo-api-check {'
if s.count(anchor)!=1:
    raise SystemExit("Nginx marker not found exactly once; stopped")
rows=[]
for path in ("start","status","webhook"):
    loc=f"/zivo-pilot-qa/{path}"
    block=f"""    location = {loc} {{
        access_log off;
        client_max_body_size {'256k' if path == 'webhook' else '8k'};
        proxy_set_header Host $host;
        proxy_set_header Authorization $http_authorization;
        proxy_connect_timeout 3s;
        proxy_read_timeout 30s;
        proxy_pass http://127.0.0.1:{port};
    }}
"""
    pat=r"(?m)^    location = "+re.escape(loc)+r" \{\n(?:        [^\n]*\n)*    \}\n"
    found=re.findall(pat,s)
    if found and (len(found)!=1 or found[0]!=block):
        raise SystemExit("Existing Android sandbox path is unexpected; stopped")
    if not found:
        if loc in s:
            raise SystemExit("Existing Android sandbox path needs review; stopped")
        rows.append(block)
Path(out).write_text(s.replace(anchor,''.join(rows)+anchor))
PY_NGINX
cat >"$tmp/android_sandbox.py" <<'PY_FACTORY'
"""Zivo native Android Test Mode only. No live webhook fallback or Atlas access."""
import asyncio
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from bson import ObjectId
from fastapi import FastAPI, HTTPException
import httpx
from mongomock_motor import AsyncMongoMockClient
from pilot import Pilot
from pilot_runtime import create_runtime
import payments

ZONE = ZoneInfo("Asia/Kolkata")
CLINIC, DOCTOR = ObjectId("01" * 12), ObjectId("02" * 12)
FIELDS = {
    "RAZORPAY_KEY_ID": r"rzp_test_[A-Za-z0-9]{6,64}",
    "RAZORPAY_KEY_SECRET": r"[A-Za-z0-9]{8,100}",
    "RAZORPAY_WEBHOOK_SECRET": r"[A-Za-z0-9]{16,100}",
    "ZIVO_TEST_LINKED_ACCOUNT": r"acc_[A-Za-z0-9]{8,64}",
    "ZIVO_TEST_ACCESS_DIGEST": r"[a-f0-9]{64}",
    "ZIVO_TEST_REFERENCE": r"zp_[a-f0-9]{32}",
}
PUBLIC = {
    ("POST", "/zivo-pilot-qa/start"): "/zivo-pilot/start",
    ("GET", "/zivo-pilot-qa/status"): "/zivo-pilot/status",
    ("POST", "/zivo-pilot-qa/webhook"): "/api/v2/payment/webhook",
}

def factory():
    if any(os.getenv(name) for name in ("MONGO_URL", "MONGO_URI", "MONGODB_URI", "DATABASE_URL")):
        raise RuntimeError("Sandbox refuses database credentials")
    settings = {key: os.getenv(key, "") for key in FIELDS}
    if not all(re.fullmatch(expr, settings[key]) for key, expr in FIELDS.items()):
        raise RuntimeError("Valid, separate Test Mode settings are required")
    os.environ["ZIVO_BOOKING_FEE_CLINIC_IDS"] = str(CLINIC)
    recipient = settings["ZIVO_TEST_LINKED_ACCOUNT"]
    def now():
        return datetime.now(ZONE)
    def today():
        return now().date().isoformat()
    def daily_key(city, clinic, doctor, booking_date=None):
        return "_".join((city.strip().lower(), clinic.strip().lower(), doctor.strip().lower(), booking_date or today()))
    cfg = Pilot(str(CLINIC), str(DOCTOR), recipient, settings["ZIVO_TEST_REFERENCE"],
                settings["ZIVO_TEST_ACCESS_DIGEST"], int((now() + timedelta(minutes=55)).timestamp()), "test")
    backing = AsyncMongoMockClient()["zivo_android_ephemeral_test"]
    class TestSession:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return None
        async def with_transaction(self, callback):
            return await callback(None)
    async def session():
        return TestSession()
    class SyntheticDB:
        client = SimpleNamespace(start_session=session)
        def __getattr__(self, name):
            return getattr(backing, name)
    db = SyntheticDB()
    async def test_activation(method, path, payload=None):
        if method == "GET" and path == f"accounts/{recipient}/products/android-qa-fixture":
            return {"activation_status": "activated"}
        raise HTTPException(404, "Not an Android test fixture")
    payments.route_request = test_activation
    async def lookup_order(oid):
        async with httpx.AsyncClient(timeout=10, auth=(settings["RAZORPAY_KEY_ID"], settings["RAZORPAY_KEY_SECRET"]), trust_env=False) as client:
            r = await client.get(f"https://api.razorpay.com/v1/orders/{oid}")
            r.raise_for_status()
            return r.json()
    async def never_forward(data, headers):
        # A signed but unrelated Test event can be acknowledged, never relayed.
        return httpx.Response(200, json={"ignored": True})
    inner = create_runtime(cfg, db, today=today, daily_key=daily_key, india_now=now,
        secret=settings["RAZORPAY_WEBHOOK_SECRET"], lookup_order=lookup_order, send_current=never_forward)
    @asynccontextmanager
    async def lifespan(_):
        await db.hospitals.insert_one({"_id":CLINIC, "name":"Zivo Test Clinic", "city":"qa-city",
            "approval_status":"approved", "linked_account_id":recipient, "product_id":"android-qa-fixture"})
        await db.doctors.insert_one({"_id":DOCTOR, "name":"Test Doctor", "city":"qa-city",
            "hospital_name":"Zivo Test Clinic", "opd_fees":20, "is_available":True,
            "opd_timing": dict.fromkeys(("monday","tuesday","wednesday","thursday","friday","saturday","sunday"),"00:00 - 23:59")})
        yield
    outer = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    callback_lock = asyncio.Lock()
    @outer.middleware("http")
    async def serialize_test_callback(request, call_next):
        if request.url.path == "/zivo-pilot-qa/webhook":
            async with callback_lock:
                return await call_next(request)
        return await call_next(request)
    for route in inner.routes:
        for (method, public), private in PUBLIC.items():
            if route.path == private and method in route.methods:
                outer.add_api_route(public, route.endpoint, methods=[method], include_in_schema=False)
    if len(outer.routes) != len(PUBLIC):
        raise RuntimeError("Unexpected sandbox route map")
    return outer
PY_FACTORY
chmod 0644 "$tmp/android_sandbox.py"
# Reuse locally installed test helpers when available; no credentials are read.
vendor=
for d in /opt/zivo-*/vendor /opt/zivo-*/.testlibs /opt/zivo-*/qa/vendor; do
  if [[ -d "$d/mongomock_motor" ]]; then vendor=$d; break; fi
done
if [[ -z $vendor ]]; then
  vendor="$tmp/vendor"
  "$base/python" -m pip --disable-pip-version-check --no-input --quiet --target "$vendor" --no-deps \
    mongomock-motor==0.0.36 mongomock==4.3.0 sentinels==1.1.1 packaging==25.0 pytz==2025.2
  chmod -R a+rX "$vendor"
fi
python3 - "$tmp" <<'PY_CONFIG'
import getpass, hashlib, hmac, os, re, secrets, sys
from pathlib import Path
root=Path(sys.argv[1])
vals={}
for name,prompt,pattern in (
 ("RAZORPAY_KEY_ID","Existing Razorpay TEST Key ID (hidden)",r"rzp_test_[A-Za-z0-9]{6,64}"),
 ("RAZORPAY_KEY_SECRET","Existing Razorpay TEST Key Secret (hidden)",r"[A-Za-z0-9]{8,100}"),
 ("ZIVO_TEST_LINKED_ACCOUNT","Activated Razorpay TEST linked account ID (hidden)",r"acc_[A-Za-z0-9]{8,64}"),
 ("RAZORPAY_WEBHOOK_SECRET","Choose a NEW Test webhook secret, 16+ letters/digits (hidden)",r"[A-Za-z0-9]{16,100}"),
):
   value=getpass.getpass(prompt+": ").strip()
   if not re.fullmatch(pattern,value):
       raise SystemExit("Invalid Test value; nothing started.")
   vals[name]=value
existing=Path('/etc/zivo/live-webhook.env')
if existing.is_file():
    live=re.search(r"(?m)^RAZORPAY_WEBHOOK_SECRET=(.*)$",existing.read_text())
    if live and hmac.compare_digest(live[1].strip().strip("\"'"),vals["RAZORPAY_WEBHOOK_SECRET"]):
        raise SystemExit("Choose a Test webhook secret distinct from Live.")
gate=secrets.token_hex(32)
vals["ZIVO_TEST_ACCESS_DIGEST"]=hashlib.sha256(gate.encode()).hexdigest()
vals["ZIVO_TEST_REFERENCE"]="zp_"+secrets.token_hex(16)
for path,value in ((root/'test.env',''.join(f'{k}={v}\n' for k,v in vals.items())),(root/'gate',gate)):
    with path.open('x',encoding='ascii') as f:
        f.write(value)
PY_CONFIG
systemd-run --quiet --unit="$unit" \
  -p DynamicUser=yes -p NoNewPrivileges=yes -p PrivateTmp=yes -p ProtectSystem=strict \
  -p RuntimeMaxSec=1h -p "EnvironmentFile=$tmp/test.env" \
  -p "Environment=PYTHONPATH=$tmp:$vendor:$app PYTHONDONTWRITEBYTECODE=1" \
  -p "ExecStopPost=+/usr/bin/rm -f -- $tmp/test.env" \
  "$base/python" -m uvicorn android_sandbox:factory --factory --host 127.0.0.1 --port "$port" --no-access-log
started=1
# Gate goes to curl on standard input and never on the process command line.
check() {
  printf 'header = "Authorization: Bearer %s"\n' "$(cat -- "$tmp/gate")" |
    curl --config - --noproxy '*' --max-time 5 --silent --fail "$@" |
    grep -Eq '"state"[[:space:]]*:[[:space:]]*"not_started"'
}
for _ in {1..15}; do
  if check "http://127.0.0.1:$port/zivo-pilot-qa/status"; then break; fi
  sleep 1
done
check "http://127.0.0.1:$port/zivo-pilot-qa/status" || { echo "Sandbox did not start; production untouched."; exit 1; }
if ! cmp -s "$site" "$next"; then
  cmp -s "$orig" "$site" || { echo "Nginx changed since preflight; stopped."; exit 1; }
  edited=1
  install -m "$mode" "$next" "$site"
  nginx -t && systemctl reload nginx
fi
healthy=0
for _ in {1..15}; do
  if check --connect-to "$host:443:127.0.0.1:443" "https://$host/zivo-pilot-qa/status"; then healthy=1; break; fi
  sleep 1
done
if (( ! healthy )); then
  code=$(printf 'header = "Authorization: Bearer %s"\n' "$(cat -- "$tmp/gate")" |
    curl --config - --noproxy '*' --connect-to "$host:443:127.0.0.1:443" --max-time 5 -sS -o /dev/null -w '%{http_code}' "https://$host/zivo-pilot-qa/status" || true)
  echo "Private HTTPS check failed (HTTP ${code:-000}); previous Nginx config will be restored."
  exit 1
fi
hook_status=$(curl --noproxy '*' --connect-to "$host:443:127.0.0.1:443" --max-time 5 -sS -o /dev/null -w '%{http_code}' \
  -H 'Content-Type: application/json' --data '{}' "https://$host/zivo-pilot-qa/webhook")
[[ $hook_status = 401 ]] || { echo "Unsigned test callback was not rejected."; exit 1; }
ready=1
echo 'ANDROID SANDBOX READY | NO ORDERS OR LIVE CHANGES'
echo "Razorpay TEST webhook URL: https://$host/zivo-pilot-qa/webhook"
printf 'Private code; enter only in the Android sandbox app: %s\n' "$(cat -- "$tmp/gate")"
rm -f -- "$tmp/gate"
