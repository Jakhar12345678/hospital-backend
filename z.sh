#!/usr/bin/env bash
# Run on a fresh Ubuntu EC2 VM after launch; does not switch production.
set -euo pipefail
if [[ $EUID -ne 0 ]]; then echo 'Run as: sudo bash zivo-aws-stage.sh' >&2; exit 2; fi
COMMIT=027bef3e8342dbb9c00862662964fe27be236dd6
TARGET="/opt/zivo-$COMMIT"
if [[ -e /etc/systemd/system/zivo-staging.service || -e "$TARGET" ]]; then
  echo 'A staging install already exists. No changes applied; inspect it first.' >&2
  exit 2
fi
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y git python3 python3-venv ca-certificates curl
id -u zivo >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin zivo
stage=$(mktemp -d /opt/zivo-stage.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
git -C "$stage" init --quiet
git -C "$stage" fetch --quiet --depth 1 https://github.com/Jakhar12345678/hospital-backend.git "$COMMIT"
git -C "$stage" checkout --quiet --detach FETCH_HEAD
test "$(git -C "$stage" rev-parse HEAD)" = "$COMMIT"
install -d -m 0755 "$TARGET/public"
install -m 0644 "$stage"/{main.py,payments.py,admin.html,requirements.txt} "$TARGET/"
install -m 0644 "$stage"/public/{index.html,zivo_logo.png} "$TARGET/public/"
python3 - "$TARGET/public/index.html" <<'PY'
from pathlib import Path
import sys
target = Path(sys.argv[1])
text = target.read_text(encoding="utf-8")
old = """const API_URL = ["localhost","127.0.0.1"].includes(location.hostname) ? location.origin+"/api" : "https://hospital-token-backend-tuv6.onrender.com/api";"""
if text.count(old) != 1:
    raise SystemExit("Pinned HTML did not match; stopping before startup.")
target.write_text(text.replace(old, 'const API_URL = location.origin + "/api";'), encoding="utf-8")
PY
python3 -m venv "$TARGET/.venv"
"$TARGET/.venv/bin/pip" install --disable-pip-version-check -r "$TARGET/requirements.txt"
"$TARGET/.venv/bin/python" -m py_compile "$TARGET/main.py" "$TARGET/payments.py"
install -d -m 0700 /etc/zivo
if [[ ! -e /etc/zivo/staging.env ]]; then
  install -m 0600 /dev/null /etc/zivo/staging.env
  cat > /etc/zivo/staging.env <<'ENV'
# Do not paste secrets into cloud-init, GitHub or chat.
# Add the existing MongoDB Atlas URI directly on the VM.
MONGO_URL=
# Leave Razorpay credentials unset while smoke testing the new server.
ENV
fi
cat > /etc/systemd/system/zivo-staging.service <<UNIT
[Unit]
Description=Zivo staging backend (loopback only)
After=network-online.target
Wants=network-online.target

[Service]
User=zivo
Group=zivo
WorkingDirectory=$TARGET
EnvironmentFile=/etc/zivo/staging.env
ExecStart=$TARGET/.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
printf '%s\n' 'Staging installed, not started. No public listener, DNS, DB, or webhook changes applied.'
