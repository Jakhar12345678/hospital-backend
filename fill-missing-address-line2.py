#!/usr/bin/env python3
"""Fill one missing registered address line. Does not call payment APIs."""
import getpass
import os
import re
import sys
import warnings

from pymongo import MongoClient


class Stop(Exception):
    pass


def fill(collection, city, name, prompt):
    def exact(value):
        return re.compile(r"^\s*" + re.escape(value.strip()) + r"\s*$", re.I)

    rows = list(collection.find(
        {"city": exact(city), "name": exact(name)},
        {"city": 1, "name": 1, "address_line2": 1, "route_consent": 1,
         "linked_account_id": 1, "route_lock": 1},
    ).limit(2))
    if len(rows) != 1:
        raise Stop("Clinic match was not unique. Nothing saved.")
    row = rows[0]
    if (row.get("route_consent") is not True or row.get("linked_account_id")
            or "route_lock" in row or (row.get("address_line2") or "").strip()):
        raise Stop("Clinic is not eligible for this missing-field update. Nothing saved.")
    value = prompt("Registered Address Line 2 (hidden): ").strip()
    if not 1 <= len(value) <= 100 or not any(c.isalnum() for c in value) or not value.isprintable():
        raise Stop("Address line was empty or invalid. Nothing saved.")
    if value != prompt("Enter the same line again (hidden): ").strip():
        raise Stop("Entries did not match. Nothing saved.")
    where = {"_id": row["_id"], "city": row["city"], "name": row["name"],
             "route_consent": True, "route_lock": {"$exists": False}}
    for field in ("address_line2", "linked_account_id"):
        where[field] = row[field] if field in row else {"$exists": False}
    result = collection.update_one(where, {"$set": {"address_line2": value}})
    if result.modified_count != 1:
        raise Stop("Clinic changed before saving. Nothing saved by this command.")
    check = collection.find_one({"_id": row["_id"]}, {"address_line2": 1})
    if not check or check.get("address_line2") != value:
        raise Stop("Could not verify the saved address. Check before retrying.")


def main():
    if len(sys.argv) != 3 or not all(v.strip() for v in sys.argv[1:]) or not sys.stdin.isatty():
        sys.exit("Open a private interactive terminal. Nothing saved.")
    uri = os.getenv("MONGO_URL")
    if not uri:
        sys.exit("Atlas configuration missing. Nothing saved.")
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        with MongoClient(uri, serverSelectionTimeoutMS=5000) as client:
            fill(client["hospital_master_db"].hospitals, *sys.argv[1:], getpass.getpass)
    except Stop as exc:
        sys.exit(str(exc))
    except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        sys.exit("Entry canceled or unavailable. Check status before retrying.")
    except Exception:
        sys.exit("Could not verify the update. Check status before retrying.")
    print("Address Line 2 saved and verified. No Razorpay request sent.")


if __name__ == "__main__":
    main()
