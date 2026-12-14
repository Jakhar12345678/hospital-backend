#!/usr/bin/env python3
"""Reports aggregate Live Route readiness. Performs only Mongo reads and Razorpay GETs."""
import base64, json, os, re, sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from pymongo import MongoClient

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def main():
    key=os.environ.get("RAZORPAY_KEY_ID","")
    secret=os.environ.get("RAZORPAY_KEY_SECRET","")
    uri=os.environ.get("MONGO_URL","")
    if not re.fullmatch(r"rzp_live_[A-Za-z0-9]+",key) or not secret or not uri:
        sys.exit("Expected the existing private AWS Live key and Atlas config. Nothing changed.")
    selector={"approval_status":{"$nin":["pending","rejected","suspended"]}}
    try:
        with MongoClient(uri,serverSelectionTimeoutMS=5000) as client:
            clinics=client["hospital_master_db"].hospitals
            total=clinics.count_documents(selector,maxTimeMS=5000)
            # Return no clinic names, contact information, patient info or bank records.
            rows=list(clinics.find(selector,{"_id":0,"linked_account_id":1,"product_id":1}).sort("_id",1).limit(20))
    except Exception:
        sys.exit("Atlas read-only check unavailable. Nothing changed.")
    auth=base64.b64encode(f"{key}:{secret}".encode()).decode()
    account_rule=re.compile(r"acc_[A-Za-z0-9]{8,40}")
    product_rule=re.compile(r"(?:acc_prd_|pro_|prod_)[A-Za-z0-9]{8,40}")
    def classify(row):
        acc=row.get("linked_account_id"); prod=row.get("product_id")
        if not isinstance(acc,str) or not account_rule.fullmatch(acc): return "no linked account"
        if not isinstance(prod,str) or not product_rule.fullmatch(prod): return "no product ID"
        req=Request(f"https://api.razorpay.com/v2/accounts/{acc}/products/{prod}",
                    headers={"Authorization":"Basic "+auth},method="GET")
        try:
            with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=9) as resp:
                v=json.loads(resp.read(65536))
                if v.get("id") != prod or v.get("account_id") != acc or v.get("product_name") != "route":
                    return "provider match not verified"
                return "verified activated" if v.get("activation_status")=="activated" else "not activated"
        except HTTPError as e: return f"provider HTTP {e.code}"
        except (URLError,TimeoutError,ValueError,AttributeError): return "provider result unverified"
    with ThreadPoolExecutor(max_workers=2) as pool:
        counts=Counter(pool.map(classify,rows))
    print(f"Live Route read-only: {len(rows)} of {total} visible hospital profiles checked")
    print("Verified Activated:",counts.pop("verified activated",0))
    for key,count in sorted(counts.items()): print(f"{key}: {count}")
    print("No payment, account, or patient data changed.")
if __name__=="__main__":
    main()
