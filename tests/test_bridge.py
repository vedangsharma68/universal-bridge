"""Exercise the desktop and sender API using distinct peer addresses."""

import asyncio
import base64
import hashlib
from types import SimpleNamespace
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx
import pytest

from udb import pairing
from udb.app import create_app

DESKTOP = "127.0.0.1:8765"
LAN = "192.0.2.20:8765"
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def clients(tmp_path):
    app = create_app("192.0.2.20", 8765, str(tmp_path))

    def client(host, peer):
        return httpx.AsyncClient(
            base_url=f"http://{host}",
            transport=httpx.ASGITransport(app=app, client=(peer, 50000)),
            headers={"X-UDB-Client": "1", "Origin": f"http://{host}"},
        )

    async with client(DESKTOP, "127.0.0.1") as desktop, client(LAN, "192.0.2.50") as phone:
        yield desktop, phone


async def state(desktop):
    response = await desktop.get("/api/desktop/state")
    assert response.status_code == 200
    return response.json()


async def request_pair(desktop, phone):
    invite = urlsplit((await state(desktop))["url"])
    assert invite.netloc == LAN and invite.path == "/" and not invite.query
    response = await phone.post("/api/pair", json={"token": invite.fragment})
    assert response.status_code == 200
    session = response.json()
    pending = (await state(desktop))["pairs"]
    key, = [key for key in pending if key.startswith(session["code"])]
    return {"Authorization": "Bearer " + session["token"]}, key


async def approve_pair(desktop, phone):
    auth, key = await request_pair(desktop, phone)
    response = await desktop.post(f"/api/desktop/pair/{key}", json={"approved": True})
    assert response.status_code == 204
    return auth


async def offer(phone, auth, *files):
    response = await phone.post("/api/offers", headers=auth, json={
        "files": [{"name": name, "size": size} for name, size in files]
    })
    assert response.status_code == 200
    return [item["id"] for item in response.json()]


async def approve_file(desktop, file_id):
    response = await desktop.post(f"/api/desktop/files/{file_id}", json={"approved": True})
    assert response.status_code == 204


def digest(data):
    return hashlib.sha256(data).hexdigest()


async def test_batch_transfer_and_duplicate_names(clients):
    desktop, phone = clients
    auth = await approve_pair(desktop, phone)
    contents = [b"first\x00attachment", b"another attachment", b""]
    keys = await offer(phone, auth, *(("photo.jpg", len(data)) for data in contents))
    assert len(set(keys)) == len(contents)

    for key, data in zip(keys, contents):
        status_url = f"/api/offers/{key}"
        upload_url = status_url + "/content"
        download_url = f"/download/{key}"
        headers = {**auth, "x-content-sha256": digest(data)}
        assert (await phone.get(status_url, headers=auth)).json()["status"] == "pending"
        assert (await phone.put(upload_url, headers=headers, content=data)).status_code == 409
        assert (await desktop.get(download_url)).status_code == 404

        await approve_file(desktop, key)
        upload = await phone.put(upload_url, headers=headers, content=data)
        assert upload.status_code == 200
        assert upload.json()["status"] == "ready"
        assert upload.json()["sha256"] == digest(data)
        assert upload.json()["bytes_received"] == len(data)
        assert (await phone.put(upload_url, headers=headers, content=data)).status_code == 409
        assert (await phone.get(download_url, headers=auth)).status_code == 403

    # All three saves still return the original bytes after the whole batch finishes.
    for key, data in zip(keys, contents):
        download = await desktop.get(f"/download/{key}")
        assert download.status_code == 200
        assert download.content == data
        assert 'attachment; filename="photo.jpg"' in download.headers["Content-Disposition"]
        assert download.headers["X-Content-Type-Options"] == "nosniff"


async def test_expiry_and_single_use_invitations(clients, monkeypatch):
    desktop, phone = clients
    now = 1000.0
    monkeypatch.setattr(pairing, "time", SimpleNamespace(monotonic=lambda: now))
    first = urlsplit((await state(desktop))["url"]).fragment
    now += pairing.INVITE_SECONDS + 1
    assert (await phone.post("/api/pair", json={"token": first})).status_code == 403
    second = urlsplit((await state(desktop))["url"]).fragment
    assert first != second
    auth, _ = await request_pair(desktop, phone)
    assert (await phone.post("/api/pair", json={"token": second})).status_code == 403
    assert (await phone.get("/api/session", headers=auth)).json()["status"] == "pending"
    now += pairing.SESSION_SECONDS + 1
    assert (await phone.get("/api/session", headers=auth)).status_code == 401
    assert (await state(desktop))["pairs"] == []


async def test_pairing_decision_and_file_ownership(clients):
    desktop, phone = clients
    sample = {"files": [{"name": "notes.txt", "size": 1}]}
    assert (await phone.post("/api/offers", json=sample)).status_code == 401
    auth, key = await request_pair(desktop, phone)
    assert (await phone.post("/api/offers", headers=auth, json=sample)).status_code == 403
    decision = await desktop.post(f"/api/desktop/pair/{key}", json={"approved": False})
    assert decision.status_code == 204
    assert (await phone.get("/api/session", headers=auth)).json()["status"] == "rejected"
    assert (await phone.post("/api/offers", headers=auth, json=sample)).status_code == 403

    first = await approve_pair(desktop, phone)
    second = await approve_pair(desktop, phone)
    key, = await offer(phone, first, ("notes.txt", 1))
    path = f"/api/offers/{key}"
    assert (await phone.get(path, headers=second)).status_code == 404
    response = await phone.put(path + "/content", headers={
        **second, "x-content-sha256": digest(b"x"),
    }, content=b"x")
    assert response.status_code == 404
    decision = await desktop.post(f"/api/desktop/files/{key}", json={"approved": False})
    assert decision.status_code == 204
    assert (await phone.get(path, headers=first)).json()["status"] == "rejected"
    denied = await phone.put(path + "/content", headers={
        **first, "x-content-sha256": digest(b"x"),
    }, content=b"x")
    assert denied.status_code == 409
    assert (await desktop.get(f"/download/{key}")).status_code == 404


async def test_desktop_requires_local_peer_and_host(clients):
    desktop, phone = clients
    path = "/api/desktop/state"
    assert (await phone.get(path)).status_code == 403
    for client, host in [(phone, DESKTOP), (desktop, LAN)]:
        response = await client.get(path, headers={"Host": host, "Origin": f"http://{host}"})
        assert response.status_code == 403
    unknown = await desktop.get(path, headers={"Host": "unknown.example"})
    assert unknown.status_code == 400


async def test_same_origin_and_bridge_header(clients):
    desktop, phone = clients
    invite = urlsplit((await state(desktop))["url"]).fragment
    for origin in ("http://example.org", "null"):
        response = await phone.post("/api/pair", headers={"Origin": origin}, json={"token": invite})
        assert response.status_code == 403
    request = phone.build_request("POST", "/api/pair", json={"token": invite})
    del request.headers["X-UDB-Client"]
    assert (await phone.send(request)).status_code == 403
    assert (await phone.post("/api/pair", json={"token": invite})).status_code == 200


@pytest.mark.parametrize("name", [
    "../notes.txt", "nested\\notes.txt", "CON.txt", "trailing.", "line\nbreak", "💾" * 61,
])
async def test_nonportable_names_reject_entire_batch(clients, name):
    desktop, phone = clients
    auth = await approve_pair(desktop, phone)
    response = await phone.post("/api/offers", headers=auth, json={"files": [
        {"name": "valid.txt", "size": 0}, {"name": name, "size": 0},
    ]})
    assert response.status_code == 422
    assert (await state(desktop))["files"] == []


@pytest.mark.parametrize(("chunks", "expected_digest", "expected_status"), [
    ([b"a", b"b", b"c"], digest(b"abc"), 413),
    ([b"a"], digest(b"a"), 422),
    ([b"a", b"b"], digest(b"zz"), 422),
])
async def test_invalid_stream_is_discarded_and_can_retry(
    clients, tmp_path, chunks, expected_digest, expected_status
):
    desktop, phone = clients
    auth = await approve_pair(desktop, phone)
    key, = await offer(phone, auth, ("résumé.jpg", 2))
    await approve_file(desktop, key)
    path = f"/api/offers/{key}/content"

    async def stream():
        for chunk in chunks:
            yield chunk

    request = phone.build_request("PUT", path, headers={
        **auth, "x-content-sha256": expected_digest,
    }, content=stream())
    assert "Content-Length" not in request.headers
    assert (await phone.send(request)).status_code == expected_status
    assert list(tmp_path.iterdir()) == []
    assert (await desktop.get(f"/download/{key}")).status_code == 404

    retry = await phone.put(path, content=b"ab", headers={**auth, "x-content-sha256": digest(b"ab")})
    assert retry.status_code == 200
    assert (await desktop.get(f"/download/{key}")).content == b"ab"


async def test_invalid_digest_and_declared_length(clients, tmp_path):
    desktop, phone = clients
    auth = await approve_pair(desktop, phone)
    key, = await offer(phone, auth, ("file.bin", 2))
    await approve_file(desktop, key)
    path = f"/api/offers/{key}/content"
    for value in (None, "short", digest(b"ab").upper()):
        headers = auth if value is None else {**auth, "x-content-sha256": value}
        assert (await phone.put(path, headers=headers, content=b"ab")).status_code == 400
    response = await phone.put(path, headers={**auth, "x-content-sha256": digest(b"x")}, content=b"x")
    assert response.status_code == 400
    assert list(tmp_path.iterdir()) == []


async def test_qr_rotates_with_pairing_link(clients):
    desktop, phone = clients
    initial = await state(desktop)
    prefix = "data:image/svg+xml;base64,"
    assert initial["qr"].startswith(prefix)
    root = ElementTree.fromstring(base64.b64decode(initial["qr"][len(prefix):], validate=True))
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert root.find("{http://www.w3.org/2000/svg}path") is not None
    assert (await state(desktop))["qr"] == initial["qr"]
    await request_pair(desktop, phone)
    renewed = await state(desktop)
    assert initial["url"] != renewed["url"]
    assert initial["qr"] != renewed["qr"]


async def test_partial_upload_stays_private_until_verified(clients):
    desktop, phone = clients
    auth = await approve_pair(desktop, phone)
    key, = await offer(phone, auth, ("example.txt", 2))
    await approve_file(desktop, key)
    started = asyncio.Event()
    finish = asyncio.Event()

    async def stream():
        yield b"a"
        started.set()
        await finish.wait()
        yield b"b"

    path = f"/api/offers/{key}/content"
    headers = {**auth, "x-content-sha256": digest(b"ab")}
    transfer = asyncio.create_task(phone.put(path, headers=headers, content=stream()))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        file, = (await state(desktop))["files"]
        assert file["status"] == "uploading"
        assert (await desktop.get(f"/download/{key}")).status_code == 404
        assert (await phone.put(path, headers=headers, content=b"ab")).status_code == 409
    finally:
        finish.set()
        result = await asyncio.wait_for(transfer, timeout=5)
    assert result.status_code == 200
    assert (await desktop.get(f"/download/{key}")).content == b"ab"
