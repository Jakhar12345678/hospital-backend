"""Loopback staging preflight. Deliberately has no payment or database imports."""
from http.server import BaseHTTPRequestHandler, HTTPServer

class Locked(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def reply(self):
        health=self.command=="GET" and self.path=="/health"
        code=200 if health else 423 if self.command=="POST" and self.path=="/zivo-pilot/start" else 404
        body=b'{"stage":"locked","orders_enabled":false}' if health else b'{}'
        self.send_response(code)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(body)
    do_GET=do_POST=reply

if __name__=="__main__":
    from threading import Thread
    from http.client import HTTPConnection
    with HTTPServer(("127.0.0.1",0),Locked) as server:
        t=Thread(target=server.serve_forever,daemon=True)
        t.start()
        try:
            for method,path,code in (
                ("GET","/health",200),
                ("POST","/zivo-pilot/start",423),
                ("GET","/zivo-pilot/status",404),
                ("POST","/zivo-pilot/events",404),
                ("POST","/api/v2/payment/webhook",404),
            ):
                c=HTTPConnection("127.0.0.1",server.server_port,timeout=3)
                c.request(method,path)
                response=c.getresponse()
                body=response.read()
                if response.status!=code or (path=="/health" and b'"orders_enabled":false' not in body):
                    raise SystemExit("LOCKED CHECK FAILED")
                c.close()
            print("AWS LOCKED CHECK OK: orders disabled")
        finally:
            server.shutdown()
            t.join()
