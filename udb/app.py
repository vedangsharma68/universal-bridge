"""HTTP routes for desktop controls and the paired sender."""

from base64 import b64encode
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import TypeVar

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .discovery import Discovery
from .network import connection_qr
from .pairing import Pairing
from .transfers import BatchOffer, Transfers
from .updates import SenderUpdates

STATIC = Path(__file__).parent / "static"
Model = TypeVar("Model", bound=BaseModel)


@lru_cache(maxsize=1)
def qr_data_url(url: str) -> str:
    return "data:image/svg+xml;base64," + b64encode(connection_qr(url)).decode("ascii")


class Invite(BaseModel):
    token: str = Field(min_length=1, max_length=64)


class Decision(BaseModel):
    approved: bool = Field(strict=True)


async def read_json(request: Request, model: type[Model]) -> Model:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 32 * 1024:
            raise HTTPException(413, "Request is too large.")
        body.extend(chunk)
    try:
        return model.model_validate_json(body)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_input=False, include_context=False)[0]["msg"]) from exc


def create_app(address: str, port: int, storage: str, *, discovery: Discovery | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if discovery is None:
            yield
            return
        try:
            await run_in_threadpool(discovery.start)
            yield
        finally:
            await run_in_threadpool(discovery.close)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    pairing = Pairing()
    transfers = Transfers(storage)
    updates = SenderUpdates(pairing, transfers)
    lan_host = f"{address}:{port}"
    desktop_authorities = {f"127.0.0.1:{port}"}
    host_authorities = desktop_authorities | {lan_host}
    if port == 80:
        desktop_authorities.add("127.0.0.1")
        host_authorities.update({address, "127.0.0.1"})
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def is_desktop(request: Request) -> bool:
        return (
            request.client is not None
            and request.client.host == "127.0.0.1"
            and request.headers.get("host") in desktop_authorities
        )

    def sender(request: Request, *, approved: bool = True):
        return pairing.authenticate(request.headers.get("authorization", ""), approved=approved)

    def discovery_state() -> dict:
        if discovery is None:
            return {"status": "disabled", "peers": []}
        return discovery.snapshot()

    @app.middleware("http")
    async def protect(request: Request, call_next):
        host = request.headers.get("host")
        path = request.url.path
        if host not in host_authorities:
            return JSONResponse({"detail": "Unknown host."}, status_code=400)
        if path.startswith(("/api/desktop/", "/download/")) and not is_desktop(request):
            return JSONResponse({"detail": "Desktop access only."}, status_code=403)
        if path.startswith("/api/") and (
            request.headers.get("x-udb-client") != "1"
            or request.headers.get("origin", f"http://{host}") != f"http://{host}"
        ):
            return JSONResponse({"detail": "Same-origin bridge requests only."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        )
        return response

    @app.get("/")
    async def index(request: Request):
        filename = "desktop.html" if is_desktop(request) else "sender.html"
        return FileResponse(STATIC / filename, media_type="text/html")

    @app.get("/api/desktop/state")
    async def desktop_state():
        url = f"http://{lan_host}/#{pairing.current_invite()}"
        return {
            "url": url,
            "qr": qr_data_url(url),
            "pairs": pairing.pending(),
            "files": [file.view() for file in transfers.files.values()],
            "discovery": discovery_state(),
        }

    @app.post("/api/pair")
    async def pair(request: Request):
        invite = await read_json(request, Invite)
        token, session = pairing.redeem(invite.token)
        return {"token": token, "code": session.key[:6]}

    @app.post("/api/pair/nearby")
    async def pair_nearby(request: Request):
        if discovery is None or discovery_state()["status"] != "active":
            raise HTTPException(503, "Nearby pairing is unavailable. Use the receiver’s QR code.")
        if request.client is None or not discovery.allows_peer(request.client.host):
            raise HTTPException(403, "Nearby pairing is only available on the receiver’s local network.")
        token, session = pairing.request_nearby(request.client.host)
        return {"token": token, "code": session.key[:6]}

    @app.websocket("/api/updates")
    async def sender_updates(socket: WebSocket):
        host = socket.headers.get("host")
        if host not in host_authorities or socket.headers.get("origin") != f"http://{host}":
            await socket.close(code=1008)
            return
        await updates.serve(socket)

    @app.post("/api/pair/nearby")
    async def pair_nearby(request: Request):
        if discovery is None or discovery_state()["status"] != "active":
            raise HTTPException(503, "Nearby pairing is unavailable. Use the receiver’s QR code.")
        if request.client is None or not discovery.allows_peer(request.client.host):
            raise HTTPException(403, "Nearby pairing is only available on the receiver’s local network.")
        token, session = pairing.request_nearby(request.client.host)
        return {"token": token, "code": session.key[:6]}

    @app.get("/api/session")
    async def session_status(request: Request):
        return {"status": sender(request, approved=False).status}

    @app.post("/api/desktop/pair/{key}")
    async def decide_pair(key: str, request: Request):
        decision = await read_json(request, Decision)
        pairing.decide(key, decision.approved)
        session = next(session for session in pairing.sessions.values() if session.key == key)
        updates.changed(session.key)
        return Response(status_code=204)

    @app.post("/api/offers")
    async def offer(request: Request):
        session = sender(request)
        batch = await read_json(request, BatchOffer)
        offered = transfers.offer(session.key, batch)
        updates.changed(session.key)
        return offered

    @app.get("/api/offers/{key}")
    async def offer_status(key: str, request: Request):
        return transfers.get(key, sender(request).key).view()

    @app.post("/api/desktop/files/{key}")
    async def decide_file(key: str, request: Request):
        decision = await read_json(request, Decision)
        file = transfers.get(key)
        transfers.decide(key, decision.approved)
        updates.changed(file.sender)
        return Response(status_code=204)

    @app.put("/api/offers/{key}/content")
    async def upload(key: str, request: Request):
        session = sender(request)
        file = transfers.get(key, session.key)
        result = await transfers.upload(file, request)
        updates.changed(session.key)
        return result

    @app.get("/download/{key}")
    async def download(key: str):
        file = transfers.get(key)
        if file.status != "ready":
            raise HTTPException(404, "No verified file available.")
        return FileResponse(
            transfers.storage / file.id,
            media_type="application/octet-stream",
            filename=file.name,
        )

    return app
