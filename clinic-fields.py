#!/usr/bin/env python3
"""Print only completeness labels for one authorized clinic profile. Read-only."""
import os
import re
import sys
from pymongo import MongoClient
fields=("email","contact_name","business_type","postal_code","location","address_line2","state","mobile",
        "bank_account","bank_ifsc","bank_holder","route_consent","owner_pan","business_pan","gst",
        "linked_account_id","product_id","bank_submitted")
uri=os.getenv("MONGO_URL","")
if not uri:
    sys.exit("Production Atlas config missing. Nothing changed.")
try:
    with MongoClient(uri,serverSelectionTimeoutMS=5000) as client:
        find={"city":re.compile(r"^\s*jhunjhunu\s*$",re.I),"name":re.compile(r"^\s*Praveen\s*$",re.I)}
        projection={**dict.fromkeys(fields,1),"_id":0}
        rows=list(client["hospital_master_db"].hospitals.find(find,projection).limit(2))
except Exception:
    sys.exit("Could not check Atlas securely. Nothing changed.")
if len(rows)!=1:
    sys.exit("Expected exactly one matching clinic. Nothing changed.")
p=rows[0]
def present(key):
    value=p.get(key)
    return isinstance(value,str) and bool(value.strip())
basic=fields[:11]
missing=[key for key in basic if not present(key)]
kind=str(p.get("business_type","")).strip()
if kind in ("individual","not_yet_registered") and not present("owner_pan"):
    missing.append("required owner PAN")
if kind in ("partnership","public_limited","private_limited","llp","trust","ngo","society","educational_institutes") and not all(present(k) for k in ("business_pan","gst")):
    missing.append("required business tax details")
print("One matching Praveen clinic in Jhunjhunu.")
print("Missing fields:",", ".join(missing) if missing else "none in the basic check")
print("Route consent recorded:", "yes" if p.get("route_consent") is True else "no")
print("Existing linked account saved:", "yes" if present("linked_account_id") else "no")
print("Existing product ID saved:", "yes" if present("product_id") else "no")
print("Prior bank submission flag:", "yes" if p.get("bank_submitted") is True else "no")
print("No values displayed; no data changed or provider request sent.")
