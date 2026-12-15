#!/usr/bin/env bash
set -Eeuo pipefail
umask 022
[[ $EUID == 0 ]] || exit 1
src=/opt/zivo-private-pilot-d9837b5
target=/opt/zivo-private-pilot-20261215
py=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin/python
[[ -d "$src" && ! -L "$src" && -x "$py" && -f /etc/zivo/production.env && ! -L /etc/zivo/production.env ]] || exit 1
[[ ! -e "$target" && ! -L "$target" ]] || { echo 'Single-day stage already exists; nothing overwritten.'; exit 1; }
d=$(mktemp -d /opt/zivo-today-build.XXXXXXXX)
cleanup(){ if [[ "$d" == /opt/zivo-today-build.* && -d "$d" && ! -L "$d" ]]; then rm -rf -- "$d"; fi; }
trap cleanup EXIT
chmod 0755 "$d"
while read -r file sha; do
  [[ -f "$src/$file" && ! -L "$src/$file" && "$(git hash-object "$src/$file")" == "$sha" ]] || exit 1
  install -m 0644 "$src/$file" "$d/$file"
done <<'BASE'
pilot.py 6cc991400dda1e66c29c91f7f8781888c4c7feab
pilot_runtime.py 7db18062cc79981a11f12651a1e85d2868ac1abc
payments.py 4693bfc62c815d8cffd717b4d9f258d6478402f3
BASE
install -m 0644 "$src/main.py" "$d/main.py"
mkdir "$d/public"
cd "$d"
patch --batch --forward --fuzz=0 -p0 <<'PILOT_PATCH_EOF'
--- pilot.py
+++ pilot.py
@@ -1,5 +1,7 @@
 """Opt-in single-order pilot. No app or upstream is deployed by importing this module."""
 from dataclasses import dataclass
+from datetime import date, datetime
+from zoneinfo import ZoneInfo
 import hashlib
 import hmac
 import json
@@ -22,6 +24,8 @@
     bearer_digest: str
     deadline: int
     mode: str
+    admission_on: str = ""
+    opens: int = 0
 
     def __post_init__(self):
         for regex, value in [
@@ -34,6 +38,27 @@
                 raise ValueError("Invalid pilot configuration")
         if not isinstance(self.deadline, int) or not self.deadline > 0:
             raise ValueError("Invalid pilot expiry")
+        if self.admission_on:
+            day = date.fromisoformat(self.admission_on)
+            zone = ZoneInfo("Asia/Kolkata")
+            if (type(self.opens) is not int or not 0 < self.opens < self.deadline
+                    or datetime.fromtimestamp(self.opens, zone).date() != day
+                    or datetime.fromtimestamp(self.deadline, zone).date() != day):
+                raise ValueError("Pilot schedule must be on one confirmed IST date")
+        elif self.opens or self.mode == "live":
+            raise ValueError("Live pilot requires a confirmed single-day OPD window")
+
+    def cutoff_for(self, doctor, now, standard_cutoff):
+        if not self.admission_on:
+            return standard_cutoff(doctor, lambda: now)
+        when = now.astimezone(ZoneInfo("Asia/Kolkata"))
+        if (str(doctor.get("_id")) != self.doctor_id
+                or doctor.get("is_available") is False
+                or when.date().isoformat() != self.admission_on
+                or not self.opens <= when.timestamp() < self.deadline):
+            raise HTTPException(409, "Confirmed pilot OPD window unavailable")
+        return datetime.fromtimestamp(self.deadline, when.tzinfo)
+
 
     def authorize(self, request, now, *, starting):
         auth = request.headers.get("authorization", "")
--- pilot_runtime.py
+++ pilot_runtime.py
@@ -80,6 +80,8 @@
         "clinic_id","doctor_id","recipient","reference","bearer_digest","deadline","mode",
     )}
     vals["deadline"]=int(vals["deadline"])
+    vals["admission_on"]=os.getenv("ZIVO_PILOT_ADMISSION_ON", "")
+    vals["opens"]=int(os.getenv("ZIVO_PILOT_OPENS", "0"))
     cfg = Pilot(**vals)
     if main.db is None:
         raise RuntimeError("Pilot database unavailable")
--- payments.py
+++ payments.py
@@ -190,7 +190,7 @@
         now = india_now()
         if q["booking_date"] != now.date().isoformat():
             raise HTTPException(409, "Booking day changed. Review availability again.")
-        deadline = check_open(doctor, lambda: now)
+        deadline = pilot.cutoff_for(doctor, now, check_open) if pilot is not None else check_open(doctor, lambda: now)
         cutoff_data = {"booking_cutoff": min(int(deadline.timestamp()), pilot.deadline) if pilot is not None else int(deadline.timestamp()), "doctor_id": doctor["_id"]}
         price = await booking_quote(db, hospital, doctor)
         fee, total = price["hospital_fee"], price["amount"]
@@ -257,6 +257,8 @@
                 await pilot.require_provider_receipt(payment["order_id"], gateway)
             intent=await recover_mapping(payment["order_id"])
             if not intent: return {"ok":True}
+        if pilot is None and intent.get("deployment_pilot"):
+            raise HTTPException(503, "Retain the dedicated pilot payment handler")
         if pilot is not None and intent.get("deployment_pilot") != pilot.reference:
             raise HTTPException(409, "Order is not assigned to the pilot")
         if kind == "payment.failed":
@@ -290,7 +292,8 @@
                     reason = "capture_doctor_unavailable"
                 else:
                     try:
-                        current_deadline = check_open(doctor, india_now)
+                        current_deadline = (pilot.cutoff_for(doctor, india_now(), check_open)
+                                            if pilot is not None else check_open(doctor, india_now))
                     except HTTPException:
                         reason = "capture_after_opd_cutoff"
                 if reason is None and await db.appointments.find_one(q, session=session):
PILOT_PATCH_EOF
while read -r file sha; do
  [[ "$(git hash-object "$file")" == "$sha" ]] || exit 1
done <<'RESULT'
pilot.py 0ec1309469e69a0da2d286bad0952d6c6ea458e6
pilot_runtime.py 677c5f38e91427cfc406ac3fdc4fa0b19d5ddb8c
payments.py 3090885b57dee51afdbb811de845b00fa2e0a71b
RESULT
"$py" -m py_compile pilot.py pilot_runtime.py payments.py main.py
cat > stage_window.py <<'PY'
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
import asyncio,re
import main
from payments import check_open
from pilot import Pilot

async def verify():
    h=await main.db.hospitals.find(
        {"name":{"$regex":"^Sudhu$","$options":"i"},"approval_status":"approved"},
        {"city":1,"name":1,"linked_account_id":1}).limit(2).to_list(length=2)
    if len(h)!=1 or not h[0].get("linked_account_id"):
        raise SystemExit("Confirmed clinic and linked account could not be uniquely matched.")
    m=lambda s: {"$regex":"^"+re.escape(s)+"$","$options":"i"}
    docs=await main.db.doctors.find({"city":m(h[0]["city"]),"hospital_name":m(h[0]["name"])},
        {"opd_fees":1,"is_available":1}).limit(101).to_list(length=101)
    match=[]
    for d in docs:
        try:
            if Decimal(str(d.get("opd_fees")))==Decimal(20): match.append(d)
        except (InvalidOperation,TypeError,ValueError): pass
    if len(docs)>100 or len(match)!=1: raise SystemExit("INR 20 doctor could not be uniquely matched.")
    zone=ZoneInfo("Asia/Kolkata")
    opens=datetime(2026,12,15,9,tzinfo=zone)
    closes=datetime(2026,12,15,22,tzinfo=zone)
    cfg=Pilot(str(h[0]["_id"]),str(match[0]["_id"]),h[0]["linked_account_id"],"zp_"+"0"*32,"0"*64,
              int(closes.timestamp()),"test","2026-12-15",int(opens.timestamp()))
    cfg.cutoff_for(match[0],main.payment_india_now(),check_open)
    print("SUDHU ONE-DAY PRIVATE WINDOW VERIFIED | 15 DEC 09:00–22:00 IST")
try:
    asyncio.run(verify())
except Exception as e:
    print("PRIVATE WINDOW NOT READY:",type(e).__name__)
    raise SystemExit(1)
PY
systemd-run --quiet --wait --pipe --collect --uid=ubuntu -p "WorkingDirectory=$d" \
 -p EnvironmentFile=/etc/zivo/production.env -p ProtectSystem=strict -p NoNewPrivileges=true \
 -p PrivateTmp=true /usr/bin/env -u RAZORPAY_KEY_ID -u RAZORPAY_KEY_SECRET -u RAZORPAY_WEBHOOK_SECRET \
 "$py" "$d/stage_window.py"
mv -T --no-clobber "$d" "$target"
[[ ! -e "$d" && -d "$target" ]]
echo 'PRIVATE WINDOW STAGED | PUBLIC HOURS AND LIVE WEBHOOK UNCHANGED'
