"""Exercise nearby pairing across the desktop and LAN HTTP boundaries."""

import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from udb import pairing
from udb.app import create_app


pytestmark = pytest.mark.anyio
LAN = "192.0.2.20"
PHONE = "192.0.2.50"
NEARBY = "/api/pair/nearby"
STATE = "/api/desktop/state"
PEER = {"id": "a" * 32, "name": "studio", "address": "192.0.2.30", "port": 8765}


class FakeDiscovery:
    def __init__(self, status="active"):
        self.status = status
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def close(self):
        self.closed = True

    def snapshot(self):
        assert self.started and not self.closed
        return {"status": self.status, "peers": [PEER] if self.status == "active" else []}

    def allows_peer(self, address):
        return address.startswith("192.0.2.")


@pytest.fixture
def anyio_backend():
    return "asyncio"


def client(app, peer):
    host = "127.0.0.1" if peer == "127.0.0.1" else LAN
    origin = f"http://{host}:8765"
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(peer, 50100)),
        base_url=origin,
        headers={"X-UDB-Client": "1", "Origin": origin},
    )


@asynccontextmanager
async def bridge(tmp_path, discovery):
    app = create_app(LAN, 8765, str(tmp_path), discovery=discovery)
    async with app.router.lifespan_context(app):
        async with client(app, "127.0.0.1") as desktop, client(app, PHONE) as phone:
            yield app, desktop, phone


async def get_state(desktop):
    response = await desktop.get(STATE)
    assert response.status_code == 200
    return response.json()


def authorization(session):
    return {"Authorization": "Bearer " + session["token"]}


async def qr_pair(phone, state):
    invite = urlsplit(state["url"]).fragment
    response = await phone.post("/api/pair", json={"token": invite})
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("discovery_status", [None, "disabled", "unavailable"])
async def test_manual_pairing_survives_discovery_outage(tmp_path, discovery_status):
    service = FakeDiscovery(discovery_status) if discovery_status else None
    async with bridge(tmp_path, service) as (_, desktop, phone):
        state = await get_state(desktop)
        assert state["discovery"] == {"status": discovery_status or "disabled", "peers": []}
        assert (await phone.post(NEARBY)).status_code == 503
        assert (await get_state(desktop))["pairs"] == []
        session = await qr_pair(phone, state)
        result = await phone.get("/api/session", headers=authorization(session))
        assert result.json()["status"] == "pending"
    if service is not None:
        assert service.closed


async def test_nearby_pairing_requires_both_approvals(tmp_path):
    service = FakeDiscovery()
    async with bridge(tmp_path, service) as (_, desktop, phone):
        before = await get_state(desktop)
        assert before["discovery"] == {"status": "active", "peers": [PEER]}
        assert (await phone.get(STATE)).status_code == 403
        response = await phone.post(NEARBY)
        assert response.status_code == 200
        session = response.json()
        assert set(session) == {"token", "code"}
        auth = authorization(session)
        state = await get_state(desktop)
        pending, = state["pairs"]
        assert pending.startswith(session["code"])
        assert state["url"] == before["url"]
        assert state["qr"] == before["qr"]
        assert (await phone.get("/api/session", headers=auth)).json() == {"status": "pending"}
        offer = {"files": [{"name": "nearby.txt", "size": 1}]}
        assert (await phone.post("/api/offers", headers=auth, json=offer)).status_code == 403
        decision_path = f"/api/desktop/pair/{pending}"
        assert (await phone.post(decision_path, headers=auth, json={"approved": True})).status_code == 403
        assert (await desktop.post(decision_path, json={"approved": True})).status_code == 204
        assert (await phone.get(STATE, headers=auth)).status_code == 403
        offered = await phone.post("/api/offers", headers=auth, json=offer)
        assert offered.status_code == 200
        key = offered.json()[0]["id"]
        content = f"/api/offers/{key}/content"
        headers = {**auth, "x-content-sha256": hashlib.sha256(b"x").hexdigest()}
        assert (await phone.put(content, headers=headers, content=b"x")).status_code == 409
        assert (await desktop.post(f"/api/desktop/files/{key}", json={"approved": True})).status_code == 204
        assert (await phone.put(content, headers=headers, content=b"x")).status_code == 200
        assert (await desktop.get(f"/download/{key}")).content == b"x"
    assert service.started and service.closed


async def test_nearby_source_origin_and_header(tmp_path):
    async with bridge(tmp_path, FakeDiscovery()) as (app, desktop, phone):
        response = await phone.post(NEARBY, headers={"Origin": "http://example.org"})
        assert response.status_code == 403
        request = phone.build_request("POST", NEARBY)
        del request.headers["X-UDB-Client"]
        assert (await phone.send(request)).status_code == 403
        async with client(app, "198.51.100.50") as off_subnet:
            assert (await off_subnet.post(NEARBY)).status_code == 403
        assert (await get_state(desktop))["pairs"] == []


async def test_throttle_expiration_and_qr_independence(tmp_path, monkeypatch):
    now = 2000.0
    monkeypatch.setattr(pairing, "time", SimpleNamespace(monotonic=lambda: now))
    async with bridge(tmp_path, FakeDiscovery()) as (app, desktop, phone):
        state = await get_state(desktop)
        first = await phone.post(NEARBY)
        assert first.status_code == 200
        key, = (await get_state(desktop))["pairs"]
        assert (await phone.post(NEARBY)).status_code == 429
        async with client(app, "192.0.2.51") as other:
            assert (await other.post(NEARBY)).status_code == 200
        qr_session = await qr_pair(phone, state)
        now += 91
        assert (await phone.get("/api/session", headers=authorization(first.json()))).status_code == 401
        assert (await desktop.post(f"/api/desktop/pair/{key}", json={"approved": True})).status_code == 404
        remaining = (await get_state(desktop))["pairs"]
        assert any(key.startswith(qr_session["code"]) for key in remaining)
        assert (await phone.post(NEARBY)).status_code == 200


async def test_global_pending_limit_reserves_space_for_invites(tmp_path):
    async with bridge(tmp_path, FakeDiscovery()) as (app, desktop, phone):
        for host in range(60, 64):
            async with client(app, f"192.0.2.{host}") as other:
                assert (await other.post(NEARBY)).status_code == 200
        assert (await phone.post(NEARBY)).status_code == 429
        state = await get_state(desktop)
        assert len(state["pairs"]) == 4
        await qr_pair(phone, state)


async def test_approved_nearby_sessions_expire_from_time_of_approval(tmp_path, monkeypatch):
    now = 1000.0
    monkeypatch.setattr(pairing, "time", SimpleNamespace(monotonic=lambda: now))
    async with bridge(tmp_path, FakeDiscovery()) as (app, desktop, phone):
        for host in range(60, 68):
            async with client(app, f"192.0.2.{host}") as other:
                response = await other.post(NEARBY)
                assert response.status_code == 200
                key, = (await get_state(desktop))["pairs"]
                now += 1
                decision = await desktop.post(f"/api/desktop/pair/{key}", json={"approved": True})
                assert decision.status_code == 204
        assert (await phone.post(NEARBY)).status_code == 429
        await qr_pair(phone, await get_state(desktop))
        last_auth = authorization(response.json())
        now += pairing.SESSION_SECONDS - 1
        assert (await phone.get("/api/session", headers=last_auth)).json() == {"status": "approved"}
        now += 1
        assert (await phone.get("/api/session", headers=last_auth)).status_code == 401
        assert (await phone.post(NEARBY)).status_code == 200
