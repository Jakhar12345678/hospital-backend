#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $EUID == 0 ]] || exit 1
stage=/opt/zivo-private-pilot-20261215
run=/run/zivo-pilot-preview
unit=zivo-pilot-preview.service
unitpath=/run/systemd/system/$unit
py=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin/python
uv=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin/uvicorn
for p in /etc/zivo/production.env /etc/zivo/live-razorpay.env /etc/zivo/live-webhook.env; do
  [[ -s "$p" && -f "$p" && ! -L "$p" ]] || { echo 'Expected AWS config unavailable.'; exit 1; }
done
[[ -d "$stage" && ! -L "$stage" && -x "$py" && -x "$uv" ]] || exit 1
[[ ! -e "$run" && ! -L "$run" && ! -e "$unitpath" && ! -L "$unitpath" ]] || { echo 'Private preview already staged; no overwrite.'; exit 1; }
[[ -z $(ss -H -ltn 'sport = :8016') ]] || { echo 'Preview port is occupied; no change.'; exit 1; }
systemctl is-active --quiet zivo-webhook-candidate.service || { echo 'Existing webhook is not active.'; exit 1; }
while read -r file sha; do
  [[ -f "$stage/$file" && ! -L "$stage/$file" && "$(git hash-object "$stage/$file")" == "$sha" ]] || { echo 'Preview source integrity check failed.';exit 1; }
done <<'HASHES'
main.py 33a5667ec659aa8ebf70a4bc1389669ebf01a470
pilot.py 0ec1309469e69a0da2d286bad0952d6c6ea458e6
pilot_runtime.py 677c5f38e91427cfc406ac3fdc4fa0b19d5ddb8c
payments.py 3090885b57dee51afdbb811de845b00fa2e0a71b
HASHES
created=0
cleanup(){
  local code=$?
  if ((code && created)); then
    systemctl stop "$unit" 2>/dev/null || true
    rm -f -- "$unitpath" "$run/assemble.py" "$run/verify.py" "$run/locked_preview.py" "$run/preview.env" "$run/access"
    rmdir -- "$run" || true
    systemctl daemon-reload || true
  fi
}
trap cleanup EXIT
install -d -m 0755 "$run"
created=1
cat > "$run/assemble.py" <<'PY'
import asyncio, hashlib, os, re, secrets
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo
from motor.motor_asyncio import AsyncIOMotorClient

async def config():
    uri=os.environ.get("MONGO_URL") or os.environ.get("MONGODB_URI") or os.environ.get("MONGO_URI")
    if not uri: raise RuntimeError("Missing Atlas configuration")
    motor=AsyncIOMotorClient(uri,serverSelectionTimeoutMS=5000)
    db=motor["hospital_master_db"]
    clinics=await db.hospitals.find({"name":{"$regex":"^Sudhu$","$options":"i"},
        "approval_status":"approved"},{"city":1,"name":1,"linked_account_id":1}).limit(2).to_list(length=2)
    if len(clinics)!=1: raise RuntimeError("Clinic scope not unique")
    h=clinics[0]
    recipient=h.get("linked_account_id","")
    if not re.fullmatch(r"acc_[A-Za-z0-9]{8,64}",recipient): raise RuntimeError("Invalid recipient")
    pattern=lambda s: {"$regex":"^"+re.escape(s)+"$","$options":"i"}
    doctors=await db.doctors.find({"city":pattern(h["city"]),"hospital_name":pattern(h["name"])},
        {"opd_fees":1,"is_available":1}).limit(101).to_list(length=101)
    eligible=[]
    for d in doctors:
        try:
            if Decimal(str(d.get("opd_fees")))==Decimal(20): eligible.append(d)
        except (TypeError,ValueError,InvalidOperation): pass
    if len(doctors)>100 or len(eligible)!=1 or eligible[0].get("is_available") is False:
        raise RuntimeError("Doctor scope or availability not ready")
    zone=ZoneInfo("Asia/Kolkata")
    now=datetime.now(zone)
    opens=datetime(2026,12,15,9,tzinfo=zone)
    closes=datetime(2026,12,15,22,tzinfo=zone)
    if not opens<=now<closes: raise RuntimeError("Confirmed OPD window not open")
    gate=secrets.token_hex(32)
    vals={"CLINIC_ID":str(h["_id"]),"DOCTOR_ID":str(eligible[0]["_id"]),"RECIPIENT":recipient,
          "REFERENCE":"zp_"+secrets.token_hex(16),"BEARER_DIGEST":hashlib.sha256(gate.encode()).hexdigest(),
          "DEADLINE":str(int(closes.timestamp())),"OPENS":str(int(opens.timestamp())),
          "ADMISSION_ON":"2026-12-15","MODE":"live"}
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+",v) for v in vals.values()): raise RuntimeError("Invalid pilot configuration")
    Path("/run/zivo-pilot-preview/preview.env").write_text(
        "".join("ZIVO_PILOT_"+k+"="+v+"\n" for k,v in vals.items())+
        "ZIVO_BOOKING_FEE_CLINIC_IDS="+vals["CLINIC_ID"]+"\n"
    )
    Path("/run/zivo-pilot-preview/access").write_text(gate)
    motor.close()
try:
    asyncio.run(config())
except Exception as exc:
    raise SystemExit("LOOPBACK PREVIEW SCOPE FAILED: "+type(exc).__name__)
PY
chmod 0600 "$run/assemble.py"
systemd-run --quiet --wait --pipe --collect -p "EnvironmentFile=/etc/zivo/production.env" \
    -p ProtectSystem=strict -p "ReadWritePaths=$run" -p UMask=0077 -p NoNewPrivileges=true \
    "$py" "$run/assemble.py"
cat > "$run/locked_preview.py" <<'PY'
import pilot_runtime

def create():
    app=pilot_runtime.aws_factory()
    app.router.routes[:]=[r for r in app.router.routes if getattr(r,"path",None)
                          in ("/zivo-pilot/status","/api/v2/payment/webhook")]
    return app
PY
chmod 0644 "$run/locked_preview.py"
cat > "$unitpath" <<UNIT
[Unit]
Description=Zivo checkout locked loopback preview
[Service]
Type=simple
User=ubuntu
WorkingDirectory=$stage
Environment=PYTHONPATH=$run:$stage
EnvironmentFile=/etc/zivo/production.env
EnvironmentFile=/etc/zivo/live-razorpay.env
EnvironmentFile=/etc/zivo/live-webhook.env
EnvironmentFile=$run/preview.env
ExecStart=$uv locked_preview:create --factory --host 127.0.0.1 --port 8016 --no-access-log
NoNewPrivileges=true
ProtectSystem=strict
PrivateTmp=true
RuntimeMaxSec=3h
UNIT
chmod 0644 "$unitpath"
systemctl daemon-reload
systemctl start "$unit"
ready=0
for _ in {1..15}; do
  code=$(curl -sS -o /dev/null -w '%{http_code}' --noproxy '*' --max-time 2 http://127.0.0.1:8016/zivo-pilot/status 2>/dev/null || true)
  if [[ "$code" == 404 ]]; then ready=1;break;fi
  sleep 1
done
((ready)) || { echo 'Locked receiver did not start; no live routing changed.'; exit 1; }
cat > "$run/verify.py" <<'PY'
import hashlib,hmac,os
from pathlib import Path
import httpx
raw=b'{"event":"zivo.noop.new_receiver_preview","payload":{}}'
secret=os.environ.get("RAZORPAY_WEBHOOK_SECRET","")
if not secret: raise SystemExit("Webhook config unavailable")
digest=hmac.new(secret.encode(),raw,hashlib.sha256).hexdigest()
gate=Path("/run/zivo-pilot-preview/access").read_text()
auth={"authorization":"Bearer "+gate}
with httpx.Client(trust_env=False,timeout=8,base_url="http://127.0.0.1:8016") as c:
    if c.post("/zivo-pilot/start",headers=auth,json={}).status_code!=404:
        raise SystemExit("Order route unexpectedly enabled")
    s=c.get("/zivo-pilot/status",headers=auth)
    if s.status_code!=200 or s.json()!={"state":"not_started"}:
        raise SystemExit("Unexpected preview payment state")
    u=c.post("/api/v2/payment/webhook",content=raw)
    if u.status_code!=401:
        raise SystemExit("Unsigned webhook did not fail")
    r=c.post("/api/v2/payment/webhook",content=raw,headers={"x-razorpay-signature":digest})
    if r.status_code!=200:
        raise SystemExit("Signed compatibility probe HTTP "+str(r.status_code))
print("NEW LOOPBACK RECEIVER VERIFIED | NO ORDERS OR LIVE SWITCH")
PY
chmod 0600 "$run/verify.py"
systemd-run --quiet --wait --pipe --collect -p "EnvironmentFile=/etc/zivo/live-webhook.env" \
    -p ProtectSystem=strict -p NoNewPrivileges=true "$py" "$run/verify.py"
rm -f -- "$run/access"
echo "CHECKOUT LOCKED | EXISTING LIVE WEBHOOK UNCHANGED"
