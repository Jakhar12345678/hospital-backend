#!/usr/bin/env python3
"""Submit one idempotent Route Composite sandbox request when valid test details are supplied."""
import base64
import getpass
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

if not sys.stdin.isatty():
    sys.exit("Use the interactive AWS terminal.")
key = getpass.getpass("Razorpay TEST Key ID (hidden): ").strip()
if not re.fullmatch(r"rzp_test_[A-Za-z0-9]+", key):
    sys.exit("Stopped: use one rzp_test_ Key ID only. No request sent.")
secret = getpass.getpass("Razorpay TEST Key Secret (hidden): ").strip()
if not secret or not secret.isalnum():
    sys.exit("Stopped: Test Secret paste looks invalid. No request sent.")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

ifsc = getpass.getpass("Support-approved SANDBOX IFSC (hidden): ").strip().upper()
number = getpass.getpass("Support-approved SANDBOX account number (hidden): ").strip()
name = getpass.getpass("Support-approved SANDBOX beneficiary name (hidden): ").strip()
if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", ifsc) or not re.fullmatch(r"[0-9]{6,35}", number) or not 4 <= len(name) <= 200:
    sys.exit("Stopped: incomplete or malformed sandbox details. No request sent.")
if number == "1234567890123456":
    sys.exit("Stopped: this example account already failed verification. No request sent.")
print("Test Mode only. This requests one new dummy linked account and records your acceptance of Razorpay terms for the test request.")
print("Review https://razorpay.com/terms/. Do not proceed unless Support confirmed these exact details are for sandbox testing.")
if input("If you agree, type ACCEPT TEST: ").strip() != "ACCEPT TEST":
    sys.exit("Cancelled. No request sent.")

data = {
    "type": "route",
    "tnc_accepted": True,
    "reference_id": "zivo-route-composite-sandbox-v1",
    "legal_business_name": name,
    "customer_facing_business_name": "Zivo API Sandbox Clinic",
    "business_type": "individual",
    "settlement_accounts": [{
        "method": "bank_account",
        "bank_account": {
            "account_number": number, "beneficiary_name": name,
            "code_type": "ifsc", "code": ifsc, "currency": "INR", "is_default": True
        },
    }],
}
auth = base64.b64encode(f"{key}:{secret}".encode()).decode()
request = Request(
    "https://api.razorpay.com/v2/accounts",
    data=json.dumps(data).encode(),
    headers={"Authorization": "Basic " + auth, "Content-Type": "application/json", "Idempotency-Key": "e41d2c8c-5f6a-49e6-bd88-3dd30f465e65"},
    method="POST",
)
try:
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=15) as response:
        result = json.loads(response.read(65536))
        if re.fullmatch(r"acc_[A-Za-z0-9]+", str(result.get("id", ""))):
            product = result.get("product") or result.get("product_configuration") or {}
            status = product.get("activation_status") if isinstance(product, dict) else None
            if not isinstance(status, str) or not re.fullmatch(r"[a-z_]{1,40}", status):
                status = "unknown; check Test Dashboard"
            print(f"Route TEST HTTP {response.status}: dummy linked account returned; activation={status}.")
        else:
            sys.exit(f"Route TEST HTTP {response.status}: no account ID in response. Check Test Dashboard before retrying.")
except HTTPError as error:
    try:
        error_data = json.loads(error.read(8192)).get("error", {})
        description = str(error_data.get("description", "")).replace(key, "[redacted]").replace(secret, "[redacted]").replace(number, "[redacted]").replace(name, "[redacted]")
        description = re.sub(r'\S+@\S+', '[email]', description)
        description = " ".join(description.split())[:160]
    except (ValueError, AttributeError):
        description = ""
    sys.exit(f"Route TEST HTTP {error.code}: {description or 'Provider declined the request.'}")
except (URLError, TimeoutError, ValueError, AttributeError):
    sys.exit("Route TEST: response unconfirmed. Check Test Dashboard before retrying.")
