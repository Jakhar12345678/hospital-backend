#!/usr/bin/env bash
# Stage the existing Live webhook handler on AWS without changing the Razorpay dashboard.
set -Eeuo pipefail
die(){ echo "Webhook setup stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "run with sudo"
ip=54.66.118.62
rev=cd828d9735becd7e4dc4f8a5640fbd4fc7392c21
base=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6
cfg=/etc/zivo
site=/etc/nginx/sites-available/zivo-ip-verification
link=/etc/nginx/sites-enabled/zivo-ip-verification
unit=zivo-webhook-candidate.service
unitfile=/etc/systemd/system/$unit
for n in production.env live-razorpay.env live-webhook.env; do
  [[ -f "$cfg/$n" && ! -L "$cfg/$n" && $(stat -c '%U:%a' "$cfg/$n") == root:600 ]] || die "missing or unsafe private config"
done
awk 'NR==1 && /^MONGO_URL="mongodb[+]srv:\/\/[^"]+"$/ {ok=1} END {exit !(NR==1 && ok)}' "$cfg/production.env" || die "unexpected Atlas config"
awk 'NR==1 && /^RAZORPAY_KEY_ID=rzp_live_[[:alnum:]]+$/ {k=1} NR==2 && /^RAZORPAY_KEY_SECRET=[[:alnum:]]+$/ {s=1} END {exit !(NR==2 && k && s)}' "$cfg/live-razorpay.env" || die "expected verified Live key only"
awk 'NR==1 && /^RAZORPAY_WEBHOOK_SECRET="[^"]+"$/ {ok=1} END {exit !(NR==1 && ok)}' "$cfg/live-webhook.env" || die "unexpected webhook config"
app=''
for candidate in /opt/zivo-patient-qa.*; do
  [[ -d "$candidate/.git" && ! -L "$candidate" ]] || continue
  if [[ $(git -C "$candidate" rev-parse HEAD 2>/dev/null) == "$rev" ]] &&
    git -C "$candidate" diff --quiet HEAD -- main.py payments.py public/index.html; then
    app=$candidate; break
  fi
done
[[ -n "$app" && -x "$base/.venv/bin/uvicorn" ]] || die "verified protected release not found"
[[ ! -e "$unitfile" && -z $(ss -H -lnt 'sport = :8012') ]] || die "existing webhook unit or port needs review"
[[ -f "$site" && ! -L "$site" && -L "$link" && $(readlink "$link") == "$site" ]] || die "unexpected Nginx config"
hc(){ curl --noproxy '*' --connect-to "$ip:443:127.0.0.1:443" --max-time 5 "$@"; }
[[ $(hc -sS -o /dev/null -w '%{http_code}' "https://$ip/") == 404 ]] || die "unexpected public root"
hc -fsS "https://$ip/zivo-api-check" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' || die "existing candidate health did not pass"
tmp=$(mktemp -d)
installed=0; nginx_changed=0
cleanup(){
  local rc=$?
  if ((rc && nginx_changed)); then install -m 0644 "$tmp/original" "$site"; nginx -t && systemctl reload nginx || true; fi
  if ((rc && installed)); then systemctl disable --now "$unit" >/dev/null 2>&1 || true; rm -f -- "$unitfile"; systemctl daemon-reload || true; fi
  rm -f -- "$tmp/original" "$tmp/new" "$tmp/unit"
  rmdir "$tmp"
  if ((rc)); then echo "No Razorpay Dashboard or Render change was made."; fi
}
trap cleanup EXIT
cp -- "$site" "$tmp/original"
python3 - "$tmp/original" "$tmp/new" <<'PY'
from pathlib import Path
import sys
source=Path(sys.argv[1]).read_text()
marker='''    location = /zivo-api-check {'''
if source.count(marker)!=1 or "/api/v2/payment/webhook" in source:
    raise SystemExit("Unexpected Nginx site. No changes made.")
location='''    location = /api/v2/payment/webhook {
        limit_except POST { deny all; }
        client_max_body_size 256k;
        access_log off;
        proxy_pass http://127.0.0.1:8012/api/v2/payment/webhook;
        proxy_connect_timeout 2s;
        proxy_read_timeout 30s;
    }
'''
Path(sys.argv[2]).write_text(source.replace(marker,location+marker))
PY
cat > "$tmp/unit" <<EOF
[Unit]
Description=Zivo AWS signed webhook candidate
After=network-online.target
Wants=network-online.target
[Service]
User=ubuntu
WorkingDirectory=$app
EnvironmentFile=$cfg/production.env
EnvironmentFile=$cfg/live-razorpay.env
EnvironmentFile=$cfg/live-webhook.env
UnsetEnvironment=ZIVO_ADMIN_PASSWORD
ExecStart=$base/.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8012 --no-access-log
NoNewPrivileges=true
PrivateTmp=true
Restart=on-failure
RestartSec=5s
[Install]
WantedBy=multi-user.target
EOF
install -m 0644 "$tmp/unit" "$unitfile"
installed=1
systemctl daemon-reload
systemctl enable --now "$unit"
ready=0
for _ in {1..12}; do
  if curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:8012/api/health 2>/dev/null | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then ready=1; break; fi
  sleep 1
done
((ready)) || die "webhook candidate health failed"
install -m 0644 "$tmp/new" "$site"
nginx_changed=1
nginx -t
systemctl reload nginx
url="https://$ip/api/v2/payment/webhook"
body='{"event":"zivo.readiness.check"}'
good=0
for _ in {1..12}; do
  result=$(hc -sS -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' --data "$body" "$url" || true)
  if [[ "$result" == 401 ]]; then good=1; break; fi
  sleep 1
done
((good)) || die "public AWS hook did not reject an unsigned readiness request"
sig=$(python3 - "$body" <<'PY'
import hashlib,hmac,sys
from pathlib import Path
v = Path("/etc/zivo/live-webhook.env").read_text().strip().split("=",1)[1][1:-1]
print(hmac.new(v.encode(),sys.argv[1].encode(),hashlib.sha256).hexdigest())
PY
)
hc -fsS -X POST -H 'Content-Type: application/json' -H "X-Razorpay-Signature: $sig" --data "$body" "$url" | grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' || die "signed no-op readiness request failed"
unset sig
[[ $(hc -sS -o /dev/null -w '%{http_code}' "https://$ip/") == 404 ]] || die "unexpected public booking page"
echo "AWS webhook ready: unsigned rejected and signed no-op passed. Booking is still private."
