"""Push private sender state and keep reconnects independent of HTTP uploads."""

import asyncio

from fastapi import HTTPException, WebSocket, WebSocketDisconnect

from .pairing import Pairing
from .transfers import Transfers

HEARTBEAT_SECONDS = 15
MAX_CONNECTIONS_PER_SESSION = 2


class SenderUpdates:
    def __init__(self, pairing: Pairing, transfers: Transfers):
        self.pairing = pairing
        self.transfers = transfers
        self.listeners: dict[str, set[asyncio.Event]] = {}

    def changed(self, key: str) -> None:
        for listener in self.listeners.get(key, ()):
            listener.set()

    async def serve(self, socket: WebSocket) -> None:
        await socket.accept()
        try:
            first = await asyncio.wait_for(socket.receive(), timeout=5)
            if first["type"] == "websocket.disconnect":
                return
            token = first.get("text") or ""
            session = self.pairing.authenticate(f"Bearer {token}", approved=False)
        except (HTTPException, asyncio.TimeoutError):
            await socket.close(code=4401)
            return

        listeners = self.listeners.setdefault(session.key, set())
        if len(listeners) >= MAX_CONNECTIONS_PER_SESSION:
            await socket.close(code=1013)
            return

        signal = asyncio.Event()
        signal.set()
        listeners.add(signal)
        receive = asyncio.create_task(socket.receive())
        try:
            while session.remaining() > 0:
                if signal.is_set():
                    signal.clear()
                    files = [
                        file.view() for file in self.transfers.files.values()
                        if file.sender == session.key
                    ] if session.status == "approved" else []
                    await socket.send_json({"type": "state", "status": session.status, "files": files})
                    if session.status == "rejected":
                        await socket.close(code=4403)
                        return

                change = asyncio.create_task(signal.wait())
                try:
                    done, _ = await asyncio.wait(
                        (receive, change),
                        timeout=min(HEARTBEAT_SECONDS, session.remaining()),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    if not change.done():
                        change.cancel()
                        await asyncio.gather(change, return_exceptions=True)

                if receive in done:
                    if receive.result()["type"] != "websocket.disconnect":
                        await socket.close(code=1008)
                    return
                if not done and session.remaining() > 0:
                    await socket.send_json({"type": "heartbeat"})

            await socket.close(code=4401)
        except WebSocketDisconnect:
            return
        finally:
            receive.cancel()
            await asyncio.gather(receive, return_exceptions=True)
            listeners.remove(signal)
            if not listeners:
                self.listeners.pop(session.key)
