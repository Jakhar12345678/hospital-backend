#!/usr/bin/env python3
"""Standalone Test Mode Route split probe, never connected to Zivo or MongoDB."""
import base64
import getpass
import json
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def main():
    if not sys.stdin.isatty():
        sys.exit("Run in the interactive AWS terminal.")
    key = getpass.getpass("Razorpay TEST Key ID (hidden): ").strip()
    if not re.fullmatch(r"rzp_test_[A-Za-z0-9]+", key):
        sys.exit("Stopped: use only a Test Key ID.")
    secret = getpass.getpass("Razorpay TEST Key Secret (hidden): ").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{8,100}", secret):
        sys.exit("Stopped: invalid Test Key Secret format.")
    account = getpass.getpass("Activated TEST Linked Account ID (hidden): ").strip()
    if not re.fullmatch(r"acc_[A-Za-z0-9]{8,40}", account):
        sys.exit("Stopped: expected TEST Linked Account ID.")
    auth = base64.b64encode(f"{key}:{secret}".encode()).decode()
    opener = build_opener(ProxyHandler({}), NoRedirect())
    def request(path, data=None):
        req = Request("https://api.razorpay.com" + path, data=None if data is None else json.dumps(data).encode(),
                      headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"},
                      method="GET" if data is None else "POST")
        with opener.open(req, timeout=18) as res:
            obj = json.loads(res.read(131072))
            if not isinstance(obj, dict):
                raise ValueError("invalid provider response")
            return obj
    stage = "linked account lookup"
    try:
        if request("/v2/accounts/" + account).get("id") != account:
            sys.exit("Stopped: Test account lookup did not match.")
        stage = "existing test link lookup"
        ref = "zivo-sandbox-split-01"
        query = request("/v1/payment_links?" + urlencode({"reference_id": ref}))
        items = query.get("payment_links")
        if not isinstance(items, list) or any(not isinstance(row, dict) or row.get("reference_id") != ref for row in items):
            sys.exit("Stopped: Test link lookup could not be confirmed. No link created.")
        if len(items) > 1:
            sys.exit("Stopped: multiple matching Test links. Check the dashboard; do not retry.")
        if items:
            payment_link = items[0]
            if payment_link.get("status") != "created" or payment_link.get("amount") != 10100:
                sys.exit("A previous Test link already exists. Check its status in the Test Dashboard; no new link created.")
        else:
            if input("Create one TEST checkout link for INR 101 (INR 100 Route split)? Type TEST: ").strip() != "TEST":
                sys.exit("Cancelled. No link created.")
            stage = "test link creation"
            payment_link = request("/v1/payment_links", {
                "amount": 10100, "currency": "INR", "accept_partial": False,
                "description": "Zivo Route sandbox probe - no real charge",
                "reference_id": ref, "expire_by": int(time.time()) + 3600,
                "notify": {"sms": False, "email": False}, "reminder_enable": False,
                "options": {"order": {"transfers": [{"account": account, "amount": 10000, "currency": "INR"}]}},
            })
        short_url = payment_link.get("short_url", "")
        if not isinstance(short_url, str): raise ValueError("checkout URL missing")
        u = urlsplit(short_url)
        if u.scheme != "https" or u.netloc != "rzp.io" or not u.path or payment_link.get("reference_id") != ref:
            sys.exit("Check the Test Dashboard for the matching link; no URL printed.")
        print("TEST checkout only:", short_url)
        print("Use only Razorpay Test payment details. This does not book a Zivo token.")
    except HTTPError as exc:
        sys.exit(f"Route TEST HTTP {exc.code} at {stage}. Check the Test Dashboard before retrying.")
    except (URLError, TimeoutError, ValueError):
        sys.exit(f"Route TEST response unconfirmed at {stage}. Check the Test Dashboard before retrying.")

if __name__ == "__main__":
    main()
