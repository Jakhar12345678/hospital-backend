#!/usr/bin/env bash
# Private release verification only; does not modify Nginx, Render, or payment settings.
set -Eeuo pipefail
fail(){ echo "AWS release check stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || fail "run with sudo"
rev=cd828d9735becd7e4dc4f8a5640fbd4fc7392c21
base=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6
env=/etc/zivo/production.env
unit=zivo-patient-qa.service
[[ -x "$base/.venv/bin/uvicorn" && -f "$env" && ! -L "$env" && $(stat -c '%U:%a' "$env") == root:600 ]] || fail "existing install or private config missing"
awk 'NR == 1 && /^MONGO_URL="mongodb[+]srv:\/\/[^"]+"$/ { good=1 } END { exit !(good && NR == 1) }' "$env" || fail "expected only the saved Atlas URI"
systemctl is-active --quiet zivo-production || fail "current private service not active"
[[ -z $(ss -H -lnt 'sport = :8011') ]] || fail "private QA port already in use"
stage=$(mktemp -d /opt/zivo-patient-qa.XXXXXXXX)
trap 'echo "No public traffic was changed."' EXIT
git -C "$stage" init -q
git -C "$stage" fetch -q --depth 1 https://github.com/Jakhar12345678/hospital-backend.git "$rev"
git -C "$stage" checkout -q --detach FETCH_HEAD
[[ $(git -C "$stage" rev-parse HEAD) == "$rev" ]] || fail "revision mismatch"
cmp -s "$base/requirements.txt" "$stage/requirements.txt" || fail "dependencies differ"
chmod 0755 "$stage"
"$base/.venv/bin/python" -m py_compile "$stage/main.py" "$stage/payments.py"
systemd-run --quiet --unit="$unit" -p User=ubuntu -p RuntimeMaxSec=180 \
  -p "WorkingDirectory=$stage" -p "EnvironmentFile=$env" \
  -p 'UnsetEnvironment=RAZORPAY_KEY_ID RAZORPAY_KEY_SECRET RAZORPAY_WEBHOOK_SECRET ZIVO_ADMIN_PASSWORD' \
  "$base/.venv/bin/uvicorn" main:app --host 127.0.0.1 --port 8011
healthy=0
for _ in {1..12}; do
  if curl --noproxy '*' -fsS --max-time 4 http://127.0.0.1:8011/api/health 2>/dev/null | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then healthy=1; break; fi
  sleep 1
done
if (( ! healthy )); then systemctl stop "$unit" || true; fail "candidate health did not pass"; fi
curl --noproxy '*' -fsS --max-time 8 http://127.0.0.1:8011/api/meta/cities -o /dev/null || { systemctl stop "$unit" || true; fail "read-only city list did not load"; }
curl --noproxy '*' -fsS --max-time 8 http://127.0.0.1:8011/ -o "$stage/.home-check" || { systemctl stop "$unit" || true; fail "home did not load"; }
grep -qF 'const API_URL = location.origin + "/api";' "$stage/.home-check" || { systemctl stop "$unit" || true; fail "unexpected web backend target"; }
rm -f -- "$stage/.home-check"
systemctl stop "$unit"
echo "AWS patient-protected candidate: private health, city reads and web page OK"
