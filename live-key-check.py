#!/usr/bin/env python3
"""Verify an existing Razorpay Live key from EC2 without mutating Razorpay."""
import base64
import getpass
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def main():
    if os.geteuid() != 0 or not sys.stdin.isatty():
        sys.exit("Use sudo in the existing interactive AWS terminal.")
    path = Path("/etc/zivo/live-razorpay.env")
    if path.exists() or path.is_symlink():
        sys.exit("Live key file already exists; it was not overwritten.")
    key = getpass.getpass("Existing Razorpay LIVE Key ID (hidden): ").strip()
    if not re.fullmatch(r"rzp_live_[A-Za-z0-9]{5,100}", key):
        sys.exit("Stopped: expected one existing Live Key ID. Nothing saved.")
    secret = getpass.getpass("Existing Razorpay LIVE Key Secret (hidden): ").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{8,100}", secret):
        sys.exit("Stopped: key secret format invalid. Nothing saved.")
    tag = base64.b64encode(f"{key}:{secret}".encode()).decode()
    req = Request("https://api.razorpay.com/v1/orders?count=1", headers={"Authorization": "Basic "+tag}, method="GET")
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=15) as res:
            if res.status != 200:
                sys.exit("Live key check did not pass. Nothing saved.")
    except HTTPError as e:
        sys.exit(f"Razorpay Live read-only HTTP {e.code}. Nothing saved.")
    except (URLError, TimeoutError):
        sys.exit("Razorpay Live read-only check could not connect. Nothing saved.")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError:
        sys.exit("Could not create the private key file. Nothing changed.")
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(f"RAZORPAY_KEY_ID={key}\nRAZORPAY_KEY_SECRET={secret}\n")
    print("Razorpay Live read-only HTTP 200; keys saved privately and NOT enabled.")

if __name__ == "__main__":
    main()
