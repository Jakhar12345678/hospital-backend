#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $EUID == 0 ]] || exit 1
stage=/opt/zivo-private-pilot-20261215
py=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin/python
[[ -d "$stage" && -x "$py" ]] || { echo 'Private window staging missing.'; exit 1; }
systemctl is-active --quiet zivo-webhook-candidate.service || { echo 'Existing receiver not active; stopping.'; exit 1; }
tmp=$(mktemp -d)
trap 'rm -f -- "$tmp/.env"; rmdir -- "$tmp"' EXIT
for envf in /etc/zivo/production.env /etc/zivo/live-razorpay.env /etc/zivo/live-webhook.env; do
  [[ -s "$envf" && -f "$envf" && ! -L "$envf" ]] || { echo 'Expected AWS payment config unavailable; stopping.'; exit 1; }
  cat -- "$envf"
  printf '\n'
done > "$tmp/.env"
systemd-run --quiet --wait --pipe --collect --uid=ubuntu \
  -p "WorkingDirectory=$stage" -p "EnvironmentFile=$tmp/.env" \
  -p ProtectSystem=strict -p NoNewPrivileges=true -p PrivateTmp=true \
  "$py" - <<'PY'
import asyncio, hashlib, hmac, os, re, subprocess
import httpx
import main

async def run():
    key=os.environ.get("RAZORPAY_KEY_ID","")
    api_secret=os.environ.get("RAZORPAY_KEY_SECRET","")
    hook_secret=os.environ.get("RAZORPAY_WEBHOOK_SECRET","")
    if not key.startswith("rzp_live_") or not api_secret or not hook_secret:
        raise SystemExit("LIVE CONFIG NOT READY")
    clinics=await main.db.hospitals.find(
        {"name":{"$regex":"^Sudhu$","$options":"i"},"approval_status":"approved"},
        {"linked_account_id":1,"product_id":1}
    ).limit(2).to_list(length=2)
    if len(clinics)!=1:
        raise SystemExit("LIVE CLINIC NOT UNIQUE")
    account, product=clinics[0].get("linked_account_id",""),clinics[0].get("product_id","")
    if not re.fullmatch(r"acc_[A-Za-z0-9]{8,64}",account) or not re.fullmatch(r"acc_prd_[A-Za-z0-9]{6,64}",product):
        raise SystemExit("SUDHU LINKED ACCOUNT OR PRODUCT REFERENCE MISSING")
    async with httpx.AsyncClient(timeout=10,trust_env=False,auth=(key,api_secret)) as client:
        p=await client.get("https://api.razorpay.com/v2/accounts/"+account+"/products/"+product)
    if p.status_code!=200:
        raise SystemExit("RAZORPAY ACTIVATION LOOKUP HTTP "+str(p.status_code))
    if p.json().get("activation_status")!="activated":
        raise SystemExit("RAZORPAY PRODUCT NOT ACTIVATED")
    print("SUDHU LIVE ROUTE ACTIVATED",flush=True)
    # An unrecognized event exercises signature validation without a payment/order ID.
    raw=b'{"event":"zivo.noop.readiness","payload":{}}'
    sig=hmac.new(hook_secret.encode(),raw,hashlib.sha256).hexdigest()
    cmd=["curl","--noproxy","*","--connect-to","zivo-api.duckdns.org:443:127.0.0.1:443",
         "--max-time","10","-sS","-o","/dev/null","-w","%{http_code}","-H","Content-Type: application/json",
         "-H","X-Razorpay-Signature: "+sig,"--data-binary","@-",
         "https://zivo-api.duckdns.org/api/v2/payment/webhook"]
    status=subprocess.run(cmd,input=raw,capture_output=True,check=True).stdout.decode().strip()
    if status!="200":
        raise SystemExit("EXISTING SIGNED CALLBACK HTTP "+status)
    print("EXISTING SIGNED CALLBACK 200 | NO PAYMENT OR SETTINGS CHANGE")
try:
    asyncio.run(run())
except Exception as exc:
    raise SystemExit("LIVE READINESS CHECK FAILED: "+type(exc).__name__)
PY
