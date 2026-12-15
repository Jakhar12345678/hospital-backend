#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && -t 0 ]] || { echo 'Use sudo in AWS Session Manager.'; exit 1; }
exec 9>/run/lock/zivo-full-native-test.lock
flock -n 9 || { echo "Another native sandbox setup is running."; exit 1; }
host=zivo-api.duckdns.org
site=/etc/nginx/sites-available/zivo-named-preview
port=8019
ref=cb092634bb54432dee1c2c9d5f26519983bf25a0
[[ $(readlink -f /etc/nginx/sites-enabled/zivo-named-preview) == "$site" && -f "$site" ]]
[[ -z $(ss -H -ltn "sport = :$port") ]] || { echo 'Native Test service is already running.'; exit 1; }
base=
for b in /opt/zivo-*/.venv/bin /opt/zivo-*/venv/bin /opt/zivo/venv/bin; do
  if [[ -x "$b/python" ]] && "$b/python" -c 'import fastapi, uvicorn, httpx, bson' >/dev/null 2>&1; then base="$b";break;fi
done
[[ -n "$base" ]] || { echo 'Zivo Python environment not found.'; exit 1; }
dir=$(mktemp -d /run/zivo-full-native-qa.XXXXXXXX)
chmod 0755 "$dir"
unit="zivo-full-native-qa-$(basename "$dir" | cut -d. -f2)"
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
fetch native_full_test_runtime.py a51ea769c915fc4318abc3dcf25a7eeeb509a949
vendor=
for candidate in /run/zivo-android-qa.*/vendor /opt/zivo-*/vendor /opt/zivo-*/.testlibs /opt/zivo-*/qa/vendor; do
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
if text.count(mark)!=1 or ("/zivo-full-qa/" in text and block not in text):
    raise SystemExit("Unexpected Nginx route; no changes made.")
Path(out).write_text(text if block in text else text.replace(mark,block+mark))
PY
python3 - "$dir" <<'PY'
import getpass,hashlib,hmac,os,re,secrets,stat,subprocess,sys
from pathlib import Path
dest=Path(sys.argv[1])
spec={
  "RAZORPAY_KEY_ID":(r"rzp_test_[A-Za-z0-9]{6,64}","Razorpay TEST Key ID"),
  "RAZORPAY_KEY_SECRET":(r"[A-Za-z0-9]{8,100}","Razorpay TEST Key Secret"),
  "ZIVO_TEST_LINKED_ACCOUNT":(r"acc_[A-Za-z0-9]{8,64}","Activated TEST linked account ID"),
}
vals={}
# Reuse only an existing active, root-only Test service from the same project.
for env in Path("/run").glob("zivo-android-qa.*/test.env"):
    try:
        fd=os.open(env,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,"r",encoding="ascii") as f:
            st=os.fstat(f.fileno())
            if st.st_uid!=0 or not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077: continue
            suffix=env.parent.name.split(".",1)[1]
            if not re.fullmatch(r"[A-Za-z0-9]{8}",suffix): continue
            if subprocess.run(["systemctl","is-active","--quiet",f"zivo-android-qa-{suffix}"]).returncode: continue
            data=dict(line.strip().split("=",1) for line in f if "=" in line)
            if all(re.fullmatch(pattern,data.get(key,"")) for key,(pattern,_) in spec.items()):
                vals={key:data[key] for key in spec}
                print("Existing active Test credentials reused privately.")
                break
    except (OSError,ValueError):
        continue
if not vals:
    for key,(pattern,label) in spec.items():
        value=getpass.getpass(label+" (hidden): ").strip()
        if not re.fullmatch(pattern,value): raise SystemExit("Invalid Test value; nothing started.")
        vals[key]=value
webhook=getpass.getpass("Choose a NEW Test webhook secret (16+ letters/digits, hidden): ").strip()
if not re.fullmatch(r"[A-Za-z0-9]{16,100}",webhook):raise SystemExit("Invalid Test webhook secret.")
live=Path("/etc/zivo/live-webhook.env")
if live.is_file():
    match=re.search(r"(?m)^RAZORPAY_WEBHOOK_SECRET=(.*)$",live.read_text())
    if match and hmac.compare_digest(match[1].strip().strip("\"'"),webhook):
        raise SystemExit("Choose a distinct Test webhook secret.")
gate=secrets.token_hex(32)
vals.update(RAZORPAY_WEBHOOK_SECRET=webhook,ZIVO_NATIVE_CHECKOUT_MODE="test",
    ZIVO_NATIVE_QA_GATE_DIGEST=hashlib.sha256(gate.encode()).hexdigest(),
    ZIVO_NATIVE_QA_SIGNING_SECRET=secrets.token_hex(32),
    ZIVO_NATIVE_QA_TEST_RECIPIENT=vals.pop("ZIVO_TEST_LINKED_ACCOUNT"))
for path,value in ((dest/"test.env","".join(f"{k}={v}\n" for k,v in vals.items())),(dest/"gate",gate)):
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
echo 'FULL ANDROID NATIVE TEST READY | LIVE UNCHANGED | NO ORDERS CREATED'
echo "Add this only in Razorpay Test Mode: $live_url/v2/payment/webhook"
printf 'Enter only in Zivo Full QA, never send in chat: %s\n' "$(cat -- "$dir/gate")"
rm -f -- "$dir/gate"
