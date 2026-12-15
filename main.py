"""Legacy Zivo hostname bridge. No database client or payment SDK runs here."""
from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

ORIGIN = httpx.URL("https://zivo-api.duckdns.org")
METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
HOP = {b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
       b"te", b"trailer", b"transfer-encoding", b"upgrade", b"proxy-connection"}
DROP_REQ = HOP | {b"host", b"content-length", b"accept-encoding", b"forwarded"}
DROP_RES = HOP | {b"content-length", b"content-encoding"}
CAP = 2 * 1024 * 1024

def blocked(headers):
    return {x.strip().lower() for k, v in headers if k.lower() == b"connection"
            for x in v.split(b",")}

@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                 timeout=httpx.Timeout(30.0, connect=5.0)) as client:
        app.state.backend = client
        yield

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

@app.api_route("/{rest:path}", methods=METHODS)
async def compat(request: Request, rest: str):
    if rest.startswith(("zivo-pilot", "zivo-sandbox", "zivo-preview", "zivo-api-check")):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    raw = request.scope.get("raw_path", b"/")
    if not raw.startswith(b"/") or raw.startswith(b"//"):
        return JSONResponse({"detail": "Invalid path"}, status_code=400)
    query = request.scope.get("query_string", b"")
    target = ORIGIN.copy_with(raw_path=raw + (b"?" + query if query else b""))
    if target.scheme != ORIGIN.scheme or target.host != ORIGIN.host or target.port != ORIGIN.port:
        return JSONResponse({"detail": "Invalid path"}, status_code=400)
    headers = request.headers.raw
    skip = DROP_REQ | blocked(headers)
    forwarded = [(k, v) for k, v in headers if k.lower() not in skip and not k.lower().startswith(b"x-forwarded-")]
    body = bytearray()
    try:
        async for part in request.stream():
            if len(body) + len(part) > CAP:
                return JSONResponse({"detail": "Request too large"}, status_code=413)
            body.extend(part)
        upstream = await request.app.state.backend.request(request.method, target, headers=forwarded, content=bytes(body))
    except (httpx.HTTPError, ValueError):
        return JSONResponse({"detail": "Zivo is temporarily unavailable"}, status_code=503,
                            headers={"Cache-Control": "no-store", "Retry-After": "15"})
    out = Response(upstream.content, status_code=upstream.status_code)
    exclude = DROP_RES | blocked(upstream.headers.raw) | {b"x-zivo-backend"}
    out.raw_headers.extend([(k.lower(), v) for k, v in upstream.headers.raw if k.lower() not in exclude])
    out.headers["X-Zivo-Backend"] = "aws"
    return out
