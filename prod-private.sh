#!/usr/bin/env bash
# Install only a private, non-payment production candidate on the existing EC2.
set -Eeuo pipefail
die() { echo "Private AWS setup stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "run through sudo"
base=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6
app=/opt/zivo-22ef02856571bdc84ace08e8c4332f8c07247d5e
env=/etc/zivo/production.env
unit=zivo-production.service
path=/etc/systemd/system/$unit
[[ -x "$base/.venv/bin/uvicorn" && -f "$app/main.py" && -f "$app/payments.py" ]] || die "expected installed candidate missing"
[[ -f "$env" && ! -L "$env" && $(stat -c '%U:%a' "$env") == root:600 ]] || die "production config permissions must be root:600"
awk 'NR == 1 && /^MONGO_URL="mongodb[+]srv:\/\/[^"]+"$/ { good=1 } END { exit !(good && NR == 1) }' "$env" || die "expected only the saved Atlas URI"
if [[ -e "$path" ]] || systemctl cat "$unit" >/dev/null 2>&1; then
  die "unit already exists; it was not overwritten"
fi
[[ -z $(ss -H -lnt 'sport = :8010') ]] || die "port 8010 already in use"
staged=$(mktemp)
installed=0
cleanup() {
  local code=$?
  rm -f -- "$staged"
  if (( code && installed )); then
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
    rm -f -- "$path"
    systemctl daemon-reload || true
    echo "Private service change rolled back." >&2
  fi
}
trap cleanup EXIT
cat > "$staged" <<EOF
[Unit]
Description=Zivo private AWS production candidate
After=network-online.target
Wants=network-online.target
[Service]
User=ubuntu
WorkingDirectory=$app
EnvironmentFile=$env
UnsetEnvironment=RAZORPAY_KEY_ID RAZORPAY_KEY_SECRET RAZORPAY_WEBHOOK_SECRET ZIVO_ADMIN_PASSWORD
ExecStart=$base/.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8010
NoNewPrivileges=true
PrivateTmp=true
Restart=on-failure
RestartSec=5s
[Install]
WantedBy=multi-user.target
EOF
install -m 0644 "$staged" "$path"
installed=1
systemctl daemon-reload
systemctl enable --now "$unit"
healthy=0
for _ in {1..10}; do
  if curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:8010/api/health | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then healthy=1; break; fi
  sleep 1
done
(( healthy )) || die "application health did not pass"
curl --noproxy '*' -fsS --max-time 10 http://127.0.0.1:8010/api/meta/cities -o /dev/null || die "read-only city list did not load"
systemctl is-enabled --quiet "$unit" && systemctl is-active --quiet "$unit" || die "service did not stay enabled and active"
echo "AWS production service ready (private only; payments off)"
