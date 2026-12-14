#!/usr/bin/env bash
# Expose only the already staged signed webhook on the verified AWS hostname.
set -Eeuo pipefail
die(){ echo "Named webhook setup stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "run with sudo"
name=zivo-api.duckdns.org
ip=54.66.118.62
site=/etc/nginx/sites-available/zivo-named-preview
link=/etc/nginx/sites-enabled/zivo-named-preview
[[ -f "$site" && ! -L "$site" && -L "$link" && $(readlink "$link") == "$site" ]] || die "unexpected Nginx named site"
systemctl is-active --quiet zivo-webhook-candidate || die "signed webhook service not active"
[[ $(getent ahostsv4 "$name" | awk '{print $1}' | sort -u) == "$ip" ]] || die "DNS no longer matches the AWS IP"
hc(){ curl --noproxy '*' --connect-to "$name:443:127.0.0.1:443" --max-time 6 "$@"; }
hc -fsS "https://$name/zivo-api-check" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' || die "existing named HTTPS health did not pass"
tmp=$(mktemp -d)
changed=0
cleanup(){
  local rc=$?
  if ((rc && changed)); then
    install -m 0644 "$tmp/original" "$site"
    nginx -t && systemctl reload nginx || true
    echo "Previous hostname configuration restored." >&2
  fi
  rm -f -- "$tmp/original" "$tmp/new"
  rmdir "$tmp"
}
trap cleanup EXIT
cp -- "$site" "$tmp/original"
python3 - "$tmp/original" "$tmp/new" <<'PY'
from pathlib import Path
import sys
source=Path(sys.argv[1]).read_text()
marker='    location = /zivo-api-check {'
if source.count(marker)!=1 or '/api/v2/payment/webhook' in source:
    raise SystemExit("Unexpected hostname configuration; no changes made.")
path='''    location = /api/v2/payment/webhook {
        limit_except POST { deny all; }
        client_max_body_size 256k;
        access_log off;
        proxy_pass http://127.0.0.1:8012/api/v2/payment/webhook;
        proxy_connect_timeout 2s;
        proxy_read_timeout 30s;
    }
'''
Path(sys.argv[2]).write_text(source.replace(marker,path+marker))
PY
install -m 0644 "$tmp/new" "$site"
changed=1
nginx -t
systemctl reload nginx
body='{"event":"zivo.readiness.check"}'
url="https://$name/api/v2/payment/webhook"
good=0
for _ in {1..12}; do
  if [[ $(hc -sS -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' --data "$body" "$url" || true) == 401 ]]; then good=1;break;fi
  sleep 1
done
((good)) || die "named hook did not reject an unsigned readiness request"
sig=$(python3 - "$body" <<'PY'
import hashlib,hmac,sys
from pathlib import Path
v = Path("/etc/zivo/live-webhook.env").read_text().strip().split("=",1)[1][1:-1]
print(hmac.new(v.encode(),sys.argv[1].encode(),hashlib.sha256).hexdigest())
PY
)
hc -fsS -X POST -H 'Content-Type: application/json' -H "X-Razorpay-Signature: $sig" --data "$body" "$url" | grep -Eq '"ok"[[:space:]]*:[[:space:]]*true' || die "signed no-op did not pass"
unset sig
[[ $(hc -sS -o /dev/null -w '%{http_code}' "https://$name/") == 404 ]] || die "unexpected public booking page"
echo "AWS named webhook ready: $url (Razorpay dashboard unchanged)"
