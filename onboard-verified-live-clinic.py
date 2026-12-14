#!/usr/bin/env python3
"""Onboard one verified existing Zivo clinic; no orders, transfers or traffic changes."""
import asyncio
import hashlib
import os
from pathlib import Path
import re
import sys

from motor.motor_asyncio import AsyncIOMotorClient

PAYMENTS_BLOB = "e1cf6584292ce24df5af0634f46941db07377378"
FIELDS = (
    "name", "city", "state", "email", "contact_name", "business_type", "mobile",
    "location", "address_line2", "postal_code", "bank_account", "bank_ifsc", "bank_holder"
)


class Stop(Exception):
    pass


async def onboard(db, payments, city, name):
    def exact(value):
        return re.compile(r"^\s*" + re.escape(value.strip()) + r"\s*$", re.I)

    rows = await db.hospitals.find({"city": exact(city), "name": exact(name)}).limit(2).to_list(2)
    if len(rows) != 1:
        raise Stop("Expected exactly one clinic. No Razorpay request sent.")
    clinic = rows[0]
    diagnostic = clinic.get("route_diagnostic") or {}
    if (clinic.get("route_consent") is not True or clinic.get("route_lock")
            or any(clinic.get(k) for k in ("linked_account_id", "stakeholder_id", "product_id", "bank_submitted", "route_inflight"))
            or diagnostic.get("reason") in ("duplicate_email", "uncertain")
            or clinic.get("route_status") == "provider_reconciliation_required"):
        raise Stop("Profile has existing onboarding state or lacks consent. Check Razorpay before continuing.")
    missing = [key for key in FIELDS if not isinstance(clinic.get(key), str) or not clinic[key].strip()]
    if missing:
        raise Stop("Missing fields: " + ", ".join(missing) + ". No Razorpay request sent.")
    if not 4 <= len(clinic["name"].strip()) <= 200:
        raise Stop("Saved legal business name is outside permitted length. No Razorpay request sent.")
    try:
        payments.validate_kyc(clinic.copy())
    except payments.HTTPException:
        raise Stop("Review saved business type and KYC fields. No Razorpay request sent.") from None
    await payments.resume_route(db, clinic["_id"])
    result = await db.hospitals.find_one({"_id": clinic["_id"]}, {
        "linked_account_id": 1, "bank_submitted": 1, "route_status": 1,
        "route_diagnostic": 1, "route_inflight": 1,
    })
    if not result:
        raise Stop("Could not verify result. Check Razorpay before continuing.")
    state = result.get("route_status")
    if not isinstance(state, str) or not re.fullmatch(r"[a-z_]{1,60}", state):
        state = "unknown"
    print("Live linked account saved:", "yes" if result.get("linked_account_id") else "no")
    print("Bank details submitted:", "yes" if result.get("bank_submitted") is True else "no")
    print("Route activation/status:", state)
    diagnostic = payments.admin_route_diagnostic(result)
    if diagnostic:
        print("Route step:", diagnostic["stage"])
        print("Route result:", diagnostic["message"])
        if diagnostic.get("provider_status"):
            print("Provider HTTP:", diagnostic["provider_status"])
        if diagnostic.get("field"):
            print("Provider field:", diagnostic["field"])


def main():
    if len(sys.argv) != 4 or not all(v.strip() for v in sys.argv[1:]):
        sys.exit("Missing verified application path, city or clinic name. Not started.")
    uri = os.getenv("MONGO_URL", "")
    key = os.getenv("RAZORPAY_KEY_ID", "")
    if not uri or not key.startswith("rzp_live_") or not os.getenv("RAZORPAY_KEY_SECRET"):
        sys.exit("AWS live configuration missing. No Razorpay request sent.")
    try:
        src = Path(sys.argv[1]).resolve(strict=True)
        data = (src / "payments.py").read_bytes()
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if blob != PAYMENTS_BLOB:
            raise Stop("Deployed onboarding code differs from verified version. No Razorpay request sent.")
        sys.path.insert(0, str(src))
        import payments
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
        try:
            asyncio.run(onboard(client["hospital_master_db"], payments, *sys.argv[2:]))
        finally:
            client.close()
    except Stop as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit("Onboarding result could not be verified. Check Razorpay and Zivo before retrying.")


if __name__ == "__main__":
    main()
