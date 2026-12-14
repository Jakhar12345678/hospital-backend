#!/usr/bin/env python3
"""Run one synthetic Razorpay Route account-create test. Never accepts a Live key."""
import base64
import getpass
import json
import os
import re
import sys
import uuid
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

data = {
    "type": "route",
    "email": f"zivo-sandbox-{uuid.uuid4().hex[:12]}@example.com",
    "phone": "9000090000",
    "legal_business_name": "Zivo Sandbox Clinic",
    "business_type": "individual",
    "contact_name": "Test Operator",
    "profile": {
        "category": "healthcare",
        "subcategory": "clinic",
        "addresses": {"registered": {
            "street1": "Test Address", "city": "Bengaluru", "state": "Karnataka",
            "postal_code": "560034", "country": "IN"
        }},
    },
}
auth = base64.b64encode(f"{key}:{secret}".encode()).decode()
request = Request(
    "https://api.razorpay.com/v2/accounts",
    data=json.dumps(data).encode(),
    headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"},
    method="POST",
)
try:
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=15) as response:
        result = json.loads(response.read(65536))
        if re.fullmatch(r"acc_[A-Za-z0-9]+", str(result.get("id", ""))):
            print(f"Route TEST HTTP {response.status}: dummy linked account created.")
        else:
            sys.exit(f"Route TEST HTTP {response.status}: no account ID in response. Check Test Dashboard before retrying.")
except HTTPError as error:
    try:
        error_data = json.loads(error.read(8192)).get("error", {})
        description = str(error_data.get("description", "")).replace(key, "[redacted]").replace(secret, "[redacted]")
        description = re.sub(r'\S+@\S+', '[email]', description)
        description = " ".join(description.split())[:160]
    except (ValueError, AttributeError):
        description = ""
    sys.exit(f"Route TEST HTTP {error.code}: {description or 'Provider declined the request.'}")
except (URLError, TimeoutError, ValueError, AttributeError):
    sys.exit("Route TEST: response unconfirmed. Check Test Dashboard before retrying.")
