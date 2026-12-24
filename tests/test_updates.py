"""Exercise session-scoped WebSocket updates alongside the HTTP transfer API."""

import hashlib

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from udb import pairing, updates
from udb.app import create_app

DESKTOP = "http://127.0.0.1:8765"
LAN = "http://192.0.2.20:8765"
SOCKET = "ws://192.0.2.20:8765/api/updates"
BRIDGE_HEADER = {"x-udb-client": "1"}


@pytest.fixture
def client(tmp_path):
    app = create_app("192.0.2.20", 8765, str(tmp_path))

    async def local_app(scope, receive, send):
        await app({**scope, "client": ("127.0.0.1", 50000)}, receive, send)

    with TestClient(local_app, base_url=DESKTOP, headers=BRIDGE_HEADER) as test_client:
        yield test_client


def pair(client):
    state = client.get("/api/desktop/state").json()
    invite = state["url"].rsplit("#", 1)[1]
    response = client.post(f"{LAN}/api/pair", json={"token": invite})
    response.raise_for_status()
    sender = response.json()
    return sender["token"], next(
        key for key in client.get("/api/desktop/state").json()["pairs"]
        if key.startswith(sender["code"])
    )


def decide(client, kind, key, approved=True):
    client.post(f"/api/desktop/{kind}/{key}", json={"approved": approved}).raise_for_status()


def test_push_pairing_file_approval_and_verified_upload(client):
    token, key = pair(client)
    auth = {"Authorization": f"Bearer {token}"}
    with client.websocket_connect(SOCKET, headers={"Origin": LAN}) as socket:
        socket.send_text(token)
        assert socket.receive_json() == {"type": "state", "status": "pending", "files": []}
        decide(client, "pair", key)
        assert socket.receive_json()["status"] == "approved"

        response = client.post(f"{LAN}/api/offers", headers=auth, json={
            "files": [{"name": "sample.txt", "size": 3}],
        })
        response.raise_for_status()
        file_id = response.json()[0]["id"]
        assert socket.receive_json()["files"][0]["status"] == "pending"
        decide(client, "files", file_id)
        assert socket.receive_json()["files"][0]["status"] == "approved"

        contents = b"udb"
        digest = hashlib.sha256(contents).hexdigest()
        client.put(f"{LAN}/api/offers/{file_id}/content", headers={
            **auth, "X-Content-SHA256": digest,
        }, content=contents).raise_for_status()
        file = socket.receive_json()["files"][0]
        assert file["status"] == "ready"
        assert file["sha256"] == digest
        assert client.get(f"/download/{file_id}").content == contents


def test_reconnect_recovers_missed_state_and_hides_other_offers(client):
    token, key = pair(client)
    other_token, other_key = pair(client)
    decide(client, "pair", key)
    decide(client, "pair", other_key)

    def offer(token, name):
        response = client.post(
            f"{LAN}/api/offers", headers={"Authorization": f"Bearer {token}"},
            json={"files": [{"name": name, "size": 0}]},
        )
        response.raise_for_status()
        return response.json()[0]["id"]

    own = offer(token, "own.txt")
    offer(other_token, "private.txt")
    with client.websocket_connect(SOCKET, headers={"Origin": LAN}) as socket:
        socket.send_text(token)
        assert [file["id"] for file in socket.receive_json()["files"]] == [own]
    decide(client, "files", own, approved=False)
    with client.websocket_connect(SOCKET, headers={"Origin": LAN}) as socket:
        socket.send_text(token)
        assert [(file["id"], file["status"]) for file in socket.receive_json()["files"]] == [(own, "rejected")]


@pytest.mark.parametrize(("url", "headers"), [
    (SOCKET, {}),
    (SOCKET, {"Origin": "http://example.test"}),
    ("ws://example.test/api/updates", {"Origin": "http://example.test"}),
])
def test_invalid_origin_or_host_cannot_connect(client, url, headers):
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(url, headers=headers):
        pytest.fail("Unexpectedly connected")
    assert exc.value.code == 1008


def test_token_required_and_socket_expires(client, monkeypatch):
    monkeypatch.setattr(pairing, "SESSION_SECONDS", 1)
    monkeypatch.setattr(updates, "HEARTBEAT_SECONDS", 0.05)
    token, _ = pair(client)
    with client.websocket_connect(f"{SOCKET}?token={token}", headers={"Origin": LAN}) as socket:
        socket.send_text("wrong")
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
        assert exc.value.code == 4401

    with client.websocket_connect(SOCKET, headers={"Origin": LAN}) as socket:
        socket.send_text(token)
        assert socket.receive_json()["status"] == "pending"
        assert socket.receive_json() == {"type": "heartbeat"}
        with pytest.raises(WebSocketDisconnect) as exc:
            while True:
                socket.receive_json()
        assert exc.value.code == 4401
