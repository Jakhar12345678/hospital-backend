#!/usr/bin/env bash
# Publish a read-only AWS view at /zivo-preview, not a production traffic switch.
set -Eeuo pipefail
die(){ echo "Preview stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "run with sudo"
host=zivo-api.duckdns.org
ip=54.66.118.62
site=/etc/nginx/sites-available/zivo-named-preview
web=/var/www/zivo-browse-preview
[[ -f "$site" && ! -L "$site" && ! -e "$web" && ! -L "$web" ]] || die "existing preview or unexpected site"
systemctl is-active --quiet zivo-webhook-candidate || die "protected candidate not active"
hc(){ curl --noproxy '*' --connect-to "$host:443:127.0.0.1:443" --max-time 6 "$@"; }
hc -fsS "https://$host/zivo-api-check" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' || die "named AWS health failed"
tmp=$(mktemp -d)
made=0; changed=0
cleanup(){
  local rc=$?
  if ((rc && changed)); then install -m 0644 "$tmp/original" "$site"; nginx -t && systemctl reload nginx || true; fi
  if ((rc && made)); then rm -f -- "$web/index.html"; rmdir "$web" || true; fi
  rm -f -- "$tmp/original" "$tmp/new" "$tmp/index.html"
  rmdir "$tmp"
}
trap cleanup EXIT
cp -- "$site" "$tmp/original"
cat > "$tmp/index.html" <<'HTML'
<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Zivo | AWS preview</title>
<style>body{font:1rem/1.5 system-ui,sans-serif;background:#f2f6fc;color:#142542;margin:0}main{max-width:42rem;margin:auto;padding:2rem 1rem}header,section{background:white;padding:1.2rem;border:1px solid #d6e1f0;border-radius:1rem;margin-bottom:1rem}h1{margin:.2rem 0 0;color:#123c84}label,select{display:block;width:100%;margin:.5rem 0}select{font:inherit;padding:.65rem}p{margin:.65rem 0}</style>
<main><header><small>READ-ONLY AWS PREVIEW</small><h1>Zivo</h1><p>Browse available locations. Booking, patient records, staff access and payments are not enabled on this preview.</p></header>
<section><h2>Browse by location</h2><label for="state">State</label><select id="state"><option value="">Choose a state</option></select><label for="city">City</label><select id="city" disabled><option value="">Choose a city</option></select><p id="status" role="status">Loading locations…</p></section></main>
<script>
const state=document.getElementById('state'),city=document.getElementById('city'),status=document.getElementById('status');
async function read(path){const r=await fetch('/preview-api/'+path,{cache:'no-store',credentials:'omit'});if(!r.ok)throw Error();const items=await r.json();if(!Array.isArray(items))throw Error();return items.filter(v=>typeof v==='string');}
read('states').then(items=>{items.forEach(v=>state.add(new Option(v,v)));status.textContent=items.length?'Choose a state to see its cities.':'No locations available.';}).catch(()=>{status.textContent='Could not load locations. Try again later.';});
state.onchange=async()=>{const chosen=state.value;city.replaceChildren(new Option('Choose a city',''));city.disabled=true;if(!chosen){status.textContent='Choose a state to see its cities.';return;}status.textContent='Loading cities…';try{const items=await read('cities?state='+encodeURIComponent(chosen));if(state.value!==chosen)return;items.forEach(v=>city.add(new Option(v,v)));city.disabled=!items.length;status.textContent=items.length?'Locations loaded.':'No cities available for this state.';}catch{if(state.value===chosen)status.textContent='Could not load cities.';}};
</script></html>
HTML
python3 - "$tmp/original" "$tmp/new" <<'PY'
from pathlib import Path
import sys
s=Path(sys.argv[1]).read_text()
marker='    location = /zivo-api-check {'
if s.count(marker)!=1 or '/zivo-preview' in s or '/preview-api/' in s:
    raise SystemExit("Unexpected named site; nothing changed")
extra='''    location = /zivo-preview {
        limit_except GET { deny all; }
        alias /var/www/zivo-browse-preview/index.html;
        default_type text/html;
        add_header X-Robots-Tag "noindex, nofollow" always;
        add_header Cache-Control "no-store" always;
    }
    location = /preview-api/states {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:8012/api/meta/states;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
    }
    location = /preview-api/cities {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:8012/api/meta/cities;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
    }
'''
Path(sys.argv[2]).write_text(s.replace(marker,extra+marker))
PY
install -d -m 0755 "$web"; made=1
install -m 0644 "$tmp/index.html" "$web/index.html"
install -m 0644 "$tmp/new" "$site"; changed=1
nginx -t
systemctl reload nginx
ready=0
for _ in {1..12}; do
  if hc -fsS "https://$host/zivo-preview" 2>/dev/null | grep -q 'READ-ONLY AWS PREVIEW'; then ready=1;break;fi
  sleep 1
done
((ready)) || die "page did not load"
hc -fsS "https://$host/preview-api/states" | python3 -c 'import json,sys; assert isinstance(json.load(sys.stdin), list)' || die "states unavailable"
[[ $(hc -sS -o /dev/null -w '%{http_code}' "https://$host/") == 404 ]] || die "unexpected production traffic"
echo "AWS browse preview ready: https://$host/zivo-preview (booking and payment off)"
