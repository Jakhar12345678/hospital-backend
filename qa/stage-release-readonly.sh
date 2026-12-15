#!/usr/bin/env bash
# Stage the reviewed full release privately. No writes, payments, public proxy or process changes to existing sites.
set -Eeuo pipefail
[[ $EUID = 0 ]] || { echo "Run with sudo in AWS Session Manager."; exit 1; }
commit=1577f3daa5fe0b763d20a9206291d833f8bb0a57
origin="https://raw.githubusercontent.com/Jakhar12345678/hospital-backend/$commit"
port=8018
production_env=/etc/zivo/production.env
[[ -f "$production_env" ]] || { echo "Production Atlas settings are unavailable; stopped."; exit 1; }
[[ -z $(ss -H -ltn "sport = :$port") ]] || { echo "Private release staging port is already in use; stopped."; exit 1; }
base=
actual=$(systemctl show zivo-production.service --value -p ExecStart | sed -n 's/.*path=\([^ ;]*\).*/\1/p')
[[ $actual == /opt/zivo* ]] && base=$(dirname "$actual")
if [[ -z "$base" || ! -x "$base/python" ]] || ! "$base/python" -c 'import uvicorn,motor,fastapi' >/dev/null 2>&1; then
  base=
  for x in /opt/zivo-*/.venv/bin /opt/zivo-*/venv/bin /opt/zivo/venv/bin; do
    if [[ -x "$x/python" ]] && "$x/python" -c 'import uvicorn,motor,fastapi' >/dev/null 2>&1; then base="$x";break;fi
  done
fi
[[ -n "$base" ]] || { echo "Existing server Python environment not found; stopped."; exit 1; }
dir=$(mktemp -d /run/zivo-release-verify.XXXXXXXX)
unit="zivo-release-verify-$(basename "$dir" | cut -d. -f2)"
chmod 0755 "$dir"
mkdir -m 0755 "$dir/public"
started=0; verified=0
trap 'if (( started && ! verified )); then systemctl stop "$unit" >/dev/null 2>&1 || true; fi' EXIT
fetch() {
  curl --proto '=https' -fsS --max-time 30 "$origin/$1" -o "$dir/$1"
  [[ $(git hash-object "$dir/$1") == "$2" ]] || { echo "Pinned source hash mismatch: $1"; exit 1; }
  chmod 0644 "$dir/$1"
}
fetch main.py 3c00174be3353b73f356086b519dd253a166f80d
fetch payments.py a5e37dc70435342e73c5b1c52e0304cb43792efd
fetch public/index.html a654888e2b4b0916d9c91be2b7f4bb51553eb629
fetch public/zivo_logo.png a1a549fa5f5263a2b426e4057cf84ebc046ad901
fetch admin.html 66372787e9125cb3947e17787a013f9bfb36088d
cat > "$dir/private_release_verify.py" <<'PY'
import os
from starlette.responses import JSONResponse
# Leave the existing production service untouched, using its Atlas reference
# only for ping and public state metadata. No provider/admin credentials here.
for name in tuple(os.environ):
    if name.startswith(("RAZORPAY_", "ZIVO_PILOT_")) or "ADMIN" in name.upper():
        os.environ.pop(name, None)
from main import app as candidate
allowed = {"/", "/api/health", "/api/meta/states", "/public/zivo_logo.png"}
async def app(scope, receive, send):
    if scope["type"] == "http" and (scope["method"] not in ("GET","HEAD") or scope["path"] not in allowed):
        await JSONResponse({"detail":"Private staging route disabled"}, status_code=404)(scope,receive,send)
        return
    await candidate(scope,receive,send)
PY
"$base/python" - "$dir" <<'PY'
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import sys
sys.path.insert(0,sys.argv[1])
from payments import patient_eta
now=datetime(2026,12,15,14,30,tzinfo=ZoneInfo("Asia/Kolkata"))
doctor={"opd_timing":{"tuesday":"9AM - 10PM"}}
for i in (0,5,15,48):
    d=patient_eta(doctor,now+timedelta(minutes=i),"2026-12-15",12,2,50,anchor=now)
    assert d["estimated_turn_at"]=="2026-12-15T15:20+05:30"
assert patient_eta(doctor,now+timedelta(minutes=51),"2026-12-15",12,2,50,anchor=now)["eta_state"]=="delayed"
s=Path(sys.argv[1],"public/index.html").read_text()
assert "timeZone:'Asia/Kolkata'" in s and "patientEtaText" in s
print("Clock time checks passed.")
PY
chmod 0644 "$dir/private_release_verify.py"
systemd-run --quiet --unit="$unit" -p DynamicUser=yes -p NoNewPrivileges=yes \
  -p PrivateTmp=yes -p ProtectSystem=strict -p RuntimeMaxSec=2h \
  -p "EnvironmentFile=$production_env" -p "WorkingDirectory=$dir" \
  -p "Environment=PYTHONDONTWRITEBYTECODE=1" \
  "$base/python" -m uvicorn private_release_verify:app --host 127.0.0.1 --port "$port" --no-access-log --log-level warning
started=1
local_url="http://127.0.0.1:$port"
for _ in {1..15}; do
  if curl --noproxy '*' -fsS --max-time 3 "$local_url/api/health" >/dev/null 2>&1; then break; fi
  sleep 1
done
curl --noproxy '*' -fsS --max-time 5 "$local_url/api/health" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'
curl --noproxy '*' -fsS --max-time 5 "$local_url/api/meta/states" -o /dev/null
curl --noproxy '*' -fsS --max-time 5 "$local_url/" -o "$dir/.page"
grep -q 'patientEtaText' "$dir/.page"
for path in /api/v2/payment/start /api/v2/payment/webhook /api/patient/track; do
  [[ $(curl --noproxy '*' --max-time 5 -sS -o /dev/null -w '%{http_code}' -X POST "$local_url$path") == 404 ]]
done
verified=1
echo 'AWS PRIVATE STAGING OK | ATLAS PING | IST ETA | PAYMENTS LOCKED'
echo 'LIVE WEBHOOK, RENDER, PUBLIC TRAFFIC UNCHANGED'
