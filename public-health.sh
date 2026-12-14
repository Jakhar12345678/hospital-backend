#!/usr/bin/env bash
# Publish only an exact health route for the private candidate.
set -Eeuo pipefail
die() { echo "Public health setup stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "run through sudo"
ip=54.66.118.62
site=/etc/nginx/sites-available/zivo-ip-verification
link=/etc/nginx/sites-enabled/zivo-ip-verification
[[ -f "$site" && ! -L "$site" && -L "$link" && $(readlink "$link") == "$site" ]] || die "unexpected Nginx site wiring"
systemctl is-active --quiet zivo-production || die "private candidate is not active"
hc() { curl --noproxy '*' --connect-to "$ip:443:127.0.0.1:443" --max-time 5 "$@"; }
[[ $(hc -fsS "https://$ip/zivo-aws-check") == 'Zivo AWS HTTPS OK' ]] || die "original HTTPS check did not respond"
curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:8010/api/health | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' || die "private candidate health did not pass"
[[ $(hc -sS -o /dev/null -w '%{http_code}' "https://$ip/") == 404 ]] || die "site is no longer a health-only site"
tmp=$(mktemp -d)
changed=0
cleanup() {
  local rc=$?
  if (( rc && changed )); then
    install -m 0644 "$tmp/original" "$site"
    nginx -t && systemctl reload nginx || true
    echo "Previous Nginx config restored." >&2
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
marker='''        return 200 "Zivo AWS HTTPS OK";
    }
    location / { return 404; }
}'''
if source.count(marker)!=1 or "/zivo-api-check" in source or "proxy_pass" in source:
    raise SystemExit("Existing site is not the expected health-only configuration. No changes made.")
location='''    location = /zivo-api-check {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:8010/api/health;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_connect_timeout 2s;
        proxy_read_timeout 6s;
        add_header Cache-Control "no-store" always;
    }
'''
Path(sys.argv[2]).write_text(source.replace(marker,marker.replace("    location /",location+"    location /")))
PY
install -m 0644 "$tmp/new" "$site"
changed=1
nginx -t
systemctl reload nginx
seen=0
for _ in {1..12}; do
  if hc -fsS "https://$ip/zivo-api-check" 2>/dev/null | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then
    seen=1
    break
  fi
  sleep 1
done
((seen)) || die "proxied app health did not pass after waiting for Nginx reload"
[[ $(hc -sS -o /dev/null -w '%{http_code}' "https://$ip/") == 404 ]] || die "unexpected root response"
echo "AWS public health endpoint ready (app and checkout still private)"
