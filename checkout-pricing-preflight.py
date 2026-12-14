#!/usr/bin/env python3
"""Inspect one clinic's AWS checkout configuration without payment or database writes."""
from decimal import Decimal, ROUND_CEILING
import os
from pathlib import Path
import re
import sys
from pymongo import MongoClient


class Stop(Exception):
    pass


def quote(fee, platform, rate):
    return int((Decimal(fee + platform) / (1 - rate)).to_integral_value(rounding=ROUND_CEILING))


def exact(value):
    return re.compile(r"^" + re.escape(value) + r"$", re.I)


def money(paise):
    return f"INR {Decimal(paise) / 100:.2f}"


def inspect(db, city, name, settings):
    rows = list(db.hospitals.find(
        {"city": exact(city), "name": exact(name)},
        {"approval_status": 1, "linked_account_id": 1, "product_id": 1},
    ).limit(2))
    if len(rows) != 1:
        raise Stop("Checkout could not match one exact clinic name and city. No payment started.")
    clinic = rows[0]
    blocked = clinic.get("approval_status") in {"pending", "rejected", "suspended"}
    print("Zivo clinic approval:", "blocked" if blocked else "clear")
    print("Route IDs saved:", "yes" if all(clinic.get(k) for k in ("linked_account_id", "product_id")) else "no")
    settings_doc = db.settings.find_one({"_id": "checkout"}, {"zivo_fee": 1}) or {}
    platform = int(settings_doc.get("zivo_fee", settings.get("ZIVO_FEE_PAISE", "0")))
    rate = Decimal(settings.get("ZIVO_GATEWAY_RATE", "0"))
    if platform < 0 or not rate.is_finite() or not 0 <= rate < 1:
        raise Stop("Invalid configured checkout fees. No payment started.")
    print("Zivo platform fee:", money(platform))
    print("Configured gateway add-on rate:", f"{rate * 100:.4f}%")
    doctors = db.doctors.find({"city": exact(city), "hospital_name": exact(name)},
                              {"_id": 0, "opd_fees": 1, "is_available": 1})
    fees = set()
    for d in doctors:
        try:
            p = int(Decimal(str(d.get("opd_fees"))) * 100)
        except (ArithmeticError, ValueError):
            continue
        if p > 0 and d.get("is_available") is not False:
            fees.add(p)
    print("Doctor fee configured and not marked unavailable:", "yes" if fees else "no")
    if fees:
        for p in sorted({min(fees), max(fees)}):
            print("Quote: patient", money(quote(p, platform, rate)), "| clinic transfer", money(p))
    print("No order, token or transfer created. Actual Razorpay rates not inferred.")


def main():
    try:
        _, pid, city, name = sys.argv
        if not pid.isdecimal() or int(pid) <= 1 or not all(v.strip() for v in (city, name)):
            raise Stop("AWS candidate is not running or clinic selector is missing.")
        data = (Path("/proc") / pid / "environ").read_bytes()
        wanted = (b"ZIVO_FEE_PAISE", b"ZIVO_GATEWAY_RATE")
        settings = {key.decode(): val.decode() for key, _, val in (x.partition(b"=") for x in data.split(b"\0")) if key in wanted}
        with MongoClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=5000) as client:
            inspect(client["hospital_master_db"], city.strip(), name.strip(), settings)
    except Stop as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit("Could not complete the AWS read-only pricing check. No payment started.")


if __name__ == "__main__":
    main()
