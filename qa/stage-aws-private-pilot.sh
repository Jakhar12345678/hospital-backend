#!/usr/bin/env bash
set -Eeuo pipefail
umask 022
[[ $EUID == 0 ]] || { echo 'Run this staging command with sudo.'; exit 1; }
base=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin/python
rev=d9837b56f0d8f6caadf5174dfee6877c0588ef76
target=/opt/zivo-private-pilot-d9837b5
config=/etc/zivo/production.env
[[ -x "$base" && -f "$config" && ! -L "$config" ]] || { echo 'Private stage blocked: existing Python or Atlas environment unavailable.'; exit 1; }
[[ ! -e "$target" && ! -L "$target" ]] || { echo 'Private stage already exists; nothing overwritten.'; exit 1; }
source_dir=$(mktemp -d /opt/zivo-pilot-build.XXXXXXXX)
cleanup(){ if [[ "$source_dir" == /opt/zivo-pilot-build.* && -d "$source_dir" && ! -L "$source_dir" ]]; then rm -rf -- "$source_dir"; fi; }
trap cleanup EXIT
chmod 0755 "$source_dir"
mkdir "$source_dir/public"
while read -r file sha; do
  curl -fsS --proto '=https' --max-time 25 "https://raw.githubusercontent.com/Jakhar12345678/hospital-backend/$rev/$file" -o "$source_dir/$file"
  [[ "$(git hash-object "$source_dir/$file")" == "$sha" ]] || { echo 'Private stage blocked: source verification failed.'; exit 1; }
done <<'SOURCES'
main.py 33a5667ec659aa8ebf70a4bc1389669ebf01a470
payments.py 4693bfc62c815d8cffd717b4d9f258d6478402f3
pilot.py 6cc991400dda1e66c29c91f7f8781888c4c7feab
pilot_runtime.py 7db18062cc79981a11f12651a1e85d2868ac1abc
admin.html 66372787e9125cb3947e17787a013f9bfb36088d
public/index.html 5cff52ae26cbd21ab536b54a3dfceae12f773f33
public/zivo_logo.png a1a549fa5f5263a2b426e4057cf84ebc046ad901
SOURCES
cat > "$source_dir/stage_probe.py" <<'PY'
import asyncio
from decimal import Decimal, InvalidOperation
import main
import pilot_runtime
from payments import check_open
from fastapi import HTTPException

async def inspect():
    if main.db is None:
        raise SystemExit("ATLAS NOT CONFIGURED")
    await main.db.command("ping")
    clinic = await main.db.hospitals.find(
        {"name":{"$regex":"^Sudhu$","$options":"i"}},
        {"_id":1,"name":1,"city":1,"approval_status":1,"linked_account_id":1}
    ).limit(2).to_list(length=2)
    if len(clinic)!=1:
        print("ATLAS OK | SUDHU NOT UNIQUE")
        return
    h=clinic[0]
    if h.get("approval_status") in {"pending","rejected","suspended"} or not h.get("linked_account_id"):
        print("ATLAS OK | SUDHU ROUTE NOT READY")
        return
    import re
    match=lambda s: {"$regex":"^"+re.escape(s)+"$","$options":"i"}
    docs=await main.db.doctors.find(
        {"city":match(h["city"]),"hospital_name":match(h["name"])},
        {"opd_fees":1,"opd_timing":1,"is_available":1}
    ).limit(101).to_list(length=101)
    eligible=[]
    for d in docs:
        try:
            if Decimal(str(d.get("opd_fees"))) == Decimal("20"):
                eligible.append(d)
        except (ValueError,TypeError,InvalidOperation):
            continue
    if len(docs)>100 or len(eligible)!=1:
        print("ATLAS OK | INR 20 DOCTOR NOT UNIQUE")
        return
    try:
        check_open(eligible[0],main.payment_india_now)
        print("ATLAS OK | SUDHU INR 20 | OPD OPEN")
    except HTTPException:
        print("ATLAS OK | SUDHU INR 20 | OPD CLOSED")

try:
    asyncio.run(inspect())
except Exception as exc:
    print("ATLAS READ CHECK FAILED:",type(exc).__name__)
    raise SystemExit(1)
PY
"$base" -m py_compile "$source_dir"/{main,payments,pilot,pilot_runtime,stage_probe}.py
systemd-run --quiet --wait --pipe --collect --uid=ubuntu \
  -p "WorkingDirectory=$source_dir" -p "EnvironmentFile=$config" \
  -p ProtectSystem=strict -p NoNewPrivileges=true -p PrivateTmp=true \
  /usr/bin/env -u RAZORPAY_KEY_ID -u RAZORPAY_KEY_SECRET -u RAZORPAY_WEBHOOK_SECRET \
  "$base" "$source_dir/stage_probe.py"
mv -T --no-clobber "$source_dir" "$target"
[[ ! -e "$source_dir" && -d "$target" ]] || { echo 'Private stage blocked: target appeared during setup.'; exit 1; }
echo 'PRIVATE PILOT STAGED | LIVE WEBHOOK UNCHANGED'
