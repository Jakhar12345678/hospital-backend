#!/usr/bin/env bash
# Update only the loopback Zivo staging service, without database or gateway keys.
set -Eeuo pipefail
stop() { echo "Staging stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || stop "Run with sudo on the existing EC2 staging server."
old=027bef3e8342dbb9c00862662964fe27be236dd6
rev=22ef02856571bdc84ace08e8c4332f8c07247d5e
prior=/opt/zivo-$old
dest=/opt/zivo-$rev
unit=zivo-staging.service
unitfile=/etc/systemd/system/$unit
envfile=/etc/zivo/staging.env
dir=/etc/systemd/system/$unit.d
override=$dir/10-address-fix.conf
[[ -f "$unitfile" && -x "$prior/.venv/bin/uvicorn" ]] || stop "Expected staging install is missing."
[[ $(systemctl show -p FragmentPath --value "$unit") == "$unitfile" ]] || stop "Unexpected service definition."
[[ -z $(systemctl show -p DropInPaths --value "$unit") ]] || stop "Existing staging override needs review."
[[ -f "$envfile" && ! -L "$envfile" ]] || stop "Expected staging environment file is missing."
[[ $(systemctl show -p Environment --value "$unit") == "" ]] || stop "Unexpected systemd environment override."
if grep -qEv '^([[:space:]]*#.*|[[:space:]]*|MONGO_URL=)$' "$envfile"; then
  stop "Staging environment is not blank. It has not been read aloud or changed."
fi
[[ ! -e "$override" && ! -e "$dest" ]] || stop "Candidate already exists. Check the earlier run before retrying."
stage=$(mktemp -d /opt/zivo-address-test.XXXXXXXX)
installed=0
active=0
cleanup() {
  result=$?
  if ((result && installed)); then
    if ((active)); then
      rm -f -- "$override"
      systemctl daemon-reload || true
      systemctl restart "$unit" || true
      echo "Previous staging service restored." >&2
    fi
    # A failed candidate stays available for inspection. No production service is changed.
  fi
  rm -rf -- "$stage"
}
trap cleanup EXIT
git -C "$stage" init --quiet
git -C "$stage" fetch --quiet --depth 1 https://github.com/Jakhar12345678/hospital-backend.git "$rev"
git -C "$stage" checkout --quiet --detach FETCH_HEAD
[[ $(git -C "$stage" rev-parse HEAD) == "$rev" ]] || stop "Unexpected candidate revision."
cmp -s "$prior/requirements.txt" "$stage/requirements.txt" || stop "Dependencies changed; review before switching."
install -d -m 0755 "$dest/public"
installed=1
install -m 0644 "$stage"/{main.py,payments.py,admin.html,requirements.txt} "$dest/"
install -m 0644 "$stage"/public/{index.html,zivo_logo.png} "$dest/public/"
"$prior/.venv/bin/python" - "$dest/public/index.html" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1])
original='const API_URL = ["localhost","127.0.0.1"].includes(location.hostname) ? location.origin+"/api" : "https://hospital-token-backend-tuv6.onrender.com/api";'
s=p.read_text(encoding="utf-8")
assert s.count(original)==1 and 'id="h_address_line2"' in s, "Unexpected staging HTML"
p.write_text(s.replace(original, 'const API_URL = location.origin + "/api";'),encoding="utf-8")
PY
"$prior/.venv/bin/python" -m py_compile "$dest/main.py" "$dest/payments.py"
install -d -m 0755 "$dir"
cat > "$stage/override.conf" <<UNIT
[Service]
WorkingDirectory=$dest
ExecStart=
ExecStart=$prior/.venv/bin/uvicorn --app-dir $dest main:app --host 127.0.0.1 --port 8000
UNIT
install -m 0644 "$stage/override.conf" "$override"
active=1
systemctl daemon-reload
systemctl restart "$unit"
for _ in {1..12}; do
  if curl --noproxy '*' -fsS --max-time 2 -o "$stage/home" http://127.0.0.1:8000/; then break; fi
  sleep 1
done
grep -qF 'id="h_address_line2"' "$stage/home" || stop "New staging homepage did not load."
curl --noproxy '*' -fsS --max-time 5 -o /dev/null http://127.0.0.1:8000/admin.html
health=$(curl --noproxy '*' -sS --max-time 5 -w '%{http_code}' -o /dev/null http://127.0.0.1:8000/api/health)
[[ $health == 503 ]] || stop "Unexpected database health response in deliberately credential-free staging."
systemctl is-active --quiet "$unit"
echo "AWS Zivo address fix: OK (private staging only)"
