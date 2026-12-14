#!/usr/bin/env bash
# Activate only the documented Android browse API at the final AWS hostname.
set -Eeuo pipefail
die(){ echo "Android API setup stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "run with sudo"
host=zivo-api.duckdns.org
ip=54.66.118.62
site=/etc/nginx/sites-available/zivo-named-preview
link=/etc/nginx/sites-enabled/zivo-named-preview
[[ -f "$site" && ! -L "$site" && -L "$link" && $(readlink "$link") == "$site" ]] || die "unexpected AWS hostname configuration"
systemctl is-active --quiet zivo-webhook-candidate || die "protected backend not active"
hc(){ curl --noproxy '*' --connect-to "$host:443:127.0.0.1:443" --max-time 6 "$@"; }
hc -fsS "https://$host/zivo-api-check" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' || die "named HTTPS health did not pass"
tmp=$(mktemp -d); changed=0
cleanup(){
  local rc=$?
  if ((rc && changed)); then
    install -m 0644 "$tmp/original" "$site"
    nginx -t && systemctl reload nginx || true
    echo "Previous configuration restored." >&2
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
if s.count(mark)!=1 or 'location = /api/health' in s or 'location = /api/v2/payment/start' in s:
    raise SystemExit("Unexpected or already configured named Nginx site; no changes made.")
paths=('/api/health','/api/meta/states','/api/meta/cities','/api/meta/hospitals',
       '/api/meta/doctors','/api/hospitals','/api/doctors','/public/zivo_logo.png')
block=''.join(
    '    location = %s {\n'
    '        limit_except GET OPTIONS { deny all; }\n'
    '        proxy_pass http://127.0.0.1:8012%s;\n'
    '        proxy_pass_request_body off;\n'
    '        proxy_set_header Content-Length "";\n'
    '        proxy_connect_timeout 3s;\n'
    '        proxy_read_timeout 8s;\n'
    '    }\n' % (path,path) for path in paths
)
block+='''    location = /api/v2/payment/start {
        default_type application/json;
        return 503 '{"detail":"New AWS checkout is not open for live booking yet."}';
    }
'''
Path(sys.argv[2]).write_text(s.replace(mark,block+mark))
PY
install -m 0644 "$tmp/new" "$site"; changed=1
nginx -t
systemctl reload nginx
ready=0
for _ in {1..12}; do
  if hc -fsS "https://$host/api/health" 2>/dev/null | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then ready=1; break; fi
  sleep 1
done
((ready)) || die "Android API health failed"
hc -fsS "https://$host/api/meta/states" | python3 -c 'import json,sys; assert isinstance(json.load(sys.stdin), list)' || die "states unavailable"
[[ $(hc -sS -o /dev/null -w '%{http_code}' "https://$host/api/v2/payment/start") == 503 ]] || die "checkout not safely disabled"
[[ $(hc -sS -o /dev/null -w '%{http_code}' "https://$host/admin.html") == 404 ]] || die "unexpected admin exposure"
echo "AWS Android browse API ready: https://$host/api (booking and payment remain off)"
