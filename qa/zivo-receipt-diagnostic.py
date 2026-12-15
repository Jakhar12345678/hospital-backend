"""AWS Linux loopback receipt preflight. No application imports or outbound clients."""
import argparse
import getpass
import hashlib
import hmac
import os
import re
import stat
import warnings
from http.server import BaseHTTPRequestHandler, HTTPServer

PATH = "/zivo-pilot/receipt-preflight"
LIMIT = 65536

def read_secret(path):
    if path:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise ValueError("Require a root-owned regular file with owner-only access")
            raw = f.read(1026).removesuffix(b"\n")
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            raw = getpass.getpass("Dedicated webhook secret: ").encode()
    if not 16 <= len(raw) <= 1024 or any(b < 32 for b in raw):
        raise ValueError("Invalid dedicated secret")
    return raw

class Receiver(BaseHTTPRequestHandler):
    timeout = 4
    def log_message(self, *args):
        pass

    def finish_response(self, code):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_POST(self):
        if self.path != PATH:
            return self.finish_response(404)
        sizes = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or len(sizes)!=1 or not re.fullmatch(r"[0-9]{1,8}",sizes[0]):
            return self.finish_response(400)
        size = int(sizes[0])
        if size > LIMIT:
            return self.finish_response(413)
        signatures = self.headers.get_all("X-Razorpay-Signature", [])
        if not signatures:
            print("TEST DIAG: signature missing",flush=True)
            return self.finish_response(401)
        if len(signatures)!=1 or not re.fullmatch(r"[0-9a-f]{64}",signatures[0]):
            print("TEST DIAG: invalid signature format",flush=True)
            return self.finish_response(401)
        body = self.rfile.read(size)
        expected = hmac.new(self.server.secret,body,hashlib.sha256).hexdigest()
        if len(body)!=size or not hmac.compare_digest(expected,signatures[0]):
            print("TEST DIAG: signature mismatch",flush=True)
            return self.finish_response(401)
        print("verified delivery",flush=True)
        self.finish_response(200)

class Loopback(HTTPServer):
    # Avoid HTTPServer's hostname resolution.
    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_address=self.socket.getsockname()
    def handle_error(self,*args):
        pass

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--secret-file")
    parser.add_argument("--port",type=int,default=0)
    args=parser.parse_args()
    if not (args.port==0 or 1024<=args.port<=65535):
        parser.error("Invalid loopback port")
    secret=read_secret(args.secret_file)
    with Loopback(("127.0.0.1",args.port),Receiver) as server:
        server.secret=secret
        print("loopback port",server.server_address[1],flush=True)
        server.serve_forever()
