#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || exit 1
dir=/opt/zivo-private-pilot-d9837b5
base=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin/python
[[ -f "$dir/stage_probe.py" && -x "$base" && -f /etc/zivo/production.env ]] || { echo 'Staged candidate unavailable.'; exit 1; }
systemd-run --quiet --wait --pipe --collect --uid=ubuntu \
  -p "WorkingDirectory=$dir" -p "EnvironmentFile=/etc/zivo/production.env" \
  -p ProtectSystem=strict -p NoNewPrivileges=true -p PrivateTmp=true \
  /usr/bin/env -u RAZORPAY_KEY_ID -u RAZORPAY_KEY_SECRET -u RAZORPAY_WEBHOOK_SECRET \
  "$base" - <<'PY'
import asyncio, datetime as dt, re
from decimal import Decimal, InvalidOperation
import main
from payments import check_open
from fastapi import HTTPException

def safe_range(s):
    return s if isinstance(s,str) and re.fullmatch(r"[0-9: APMapm\-–—]{3,42}",s) else None

async def read():
    h=await main.db.hospitals.find({"name":{"$regex":"^Sudhu$","$options":"i"}},
        {"city":1,"name":1}).limit(2).to_list(length=2)
    if len(h)!=1:
        print("SUDHU PROFILE NOT UNIQUE");return
    m=lambda s: {"$regex":"^"+re.escape(s)+"$","$options":"i"}
    docs=await main.db.doctors.find({"city":m(h[0]["city"]),"hospital_name":m(h[0]["name"])},
        {"opd_fees":1,"opd_timing":1,"is_available":1}).limit(101).to_list(length=101)
    eligible=[]
    for d in docs:
        try:
            if Decimal(str(d.get("opd_fees"))) == Decimal(20):
                eligible.append(d)
        except (InvalidOperation, TypeError, ValueError):
            pass
    if len(docs)>100 or len(eligible)!=1:
        print("INR 20 DOCTOR NOT UNIQUE");return
    d=eligible[0]
    now=main.payment_india_now()
    plan=d.get("opd_timing") or {}
    if not isinstance(plan,dict):
        print("OPD HOURS CONFIG INVALID");return
    if d.get("is_available") is False:
        print("DOCTOR MARKED UNAVAILABLE");return
    today=now.strftime("%A").lower()
    saved=plan.get(today,"Closed")
    try:
        check_open(d,lambda:now)
        print("CURRENT BOOKING WINDOW OPEN")
        if safe_range(saved): print("TODAY SAVED OPD:",saved)
        return
    except HTTPException:
        print("TODAY SAVED OPD:",safe_range(saved) or ("Closed" if str(saved).lower()=="closed" else "unreadable"))
    for days in range(1,8):
        t=(now+dt.timedelta(days=days)).replace(hour=0,minute=0,second=0,microsecond=0)
        try:
            check_open(d,lambda:t)
        except HTTPException:
            continue
        slot=safe_range(plan.get(t.strftime("%A").lower()))
        if slot:
            print("NEXT SAVED OPD:",t.strftime("%d %b %Y"),slot,"IST")
            return
    print("NO USABLE OPD SLOT IN THE SAVED WEEK")

try:
    asyncio.run(read())
except Exception as exc:
    print("SCHEDULE READ FAILED:",type(exc).__name__)
    raise SystemExit(1)
PY
