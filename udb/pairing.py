"""Short-lived, single-use pairing invitations and approved browser sessions."""

import secrets
import time
from dataclasses import dataclass

from fastapi import HTTPException

INVITE_SECONDS = 300
SESSION_SECONDS = 1800
MAX_SESSIONS = 16
NEARBY_PENDING_SECONDS = 90
NEARBY_RETRY_SECONDS = 10
MAX_NEARBY_PENDING = 4
MAX_NEARBY_SESSIONS = 8


@dataclass
class Session:
    key: str
    expires: float
    status: str = "pending"
    nearby: bool = False

    def remaining(self) -> float:
        return max(0.0, self.expires - time.monotonic())


class Pairing:
    def __init__(self):
        self.invite = ""
        self.invite_expiry = 0.0
        self.sessions: dict[str, Session] = {}
        self.nearby_requests: dict[str, float] = {}

    def current_invite(self) -> str:
        if time.monotonic() >= self.invite_expiry:
            self.invite = secrets.token_urlsafe(24)
            self.invite_expiry = time.monotonic() + INVITE_SECONDS
        return self.invite

    def redeem(self, invite: str) -> tuple[str, Session]:
        now = time.monotonic()
        if now >= self.invite_expiry or not secrets.compare_digest(
            invite.encode(), self.invite.encode()
        ):
            raise HTTPException(403, "This pairing link expired or was already used.")
        self.prune(now)
        if sum(not session.nearby for session in self.sessions.values()) >= MAX_SESSIONS:
            raise HTTPException(429, "Too many active pairing requests.")
        self.invite_expiry = 0
        return self.new_session(Session(secrets.token_hex(16), now + SESSION_SECONDS))

    def prune(self, now: float) -> None:
        self.sessions = {
            key: session for key, session in self.sessions.items()
            if session.expires > now
        }

    def request_nearby(self, address: str) -> tuple[str, Session]:
        now = time.monotonic()
        self.prune(now)
        self.nearby_requests = {
            source: until for source, until in self.nearby_requests.items() if until > now
        }
        if address in self.nearby_requests:
            raise HTTPException(429, "Wait a few seconds before requesting pairing again.")
        nearby = [session for session in self.sessions.values() if session.nearby]
        if (
            len(nearby) >= MAX_NEARBY_SESSIONS
            or sum(session.status == "pending" for session in nearby) >= MAX_NEARBY_PENDING
        ):
            raise HTTPException(429, "The receiver has too many nearby pairing requests. Try again shortly or scan its QR code.")
        self.nearby_requests[address] = now + NEARBY_RETRY_SECONDS
        return self.new_session(Session(secrets.token_hex(16), now + NEARBY_PENDING_SECONDS, nearby=True))

    def new_session(self, session: Session) -> tuple[str, Session]:
        token = secrets.token_urlsafe(32)
        self.sessions[token] = session
        return token, session

    def authenticate(self, authorization: str, *, approved: bool = True) -> Session:
        scheme, _, token = authorization.partition(" ")
        session = self.sessions.get(token) if scheme == "Bearer" else None
        if session is None or session.expires <= time.monotonic():
            raise HTTPException(401, "Pair again to continue.")
        if approved and session.status != "approved":
            raise HTTPException(403, "Desktop approval is required.")
        return session

    def pending(self) -> list[str]:
        now = time.monotonic()
        return [
            session.key for session in self.sessions.values()
            if session.status == "pending" and session.expires > now
        ]

    def decide(self, key: str, approved: bool) -> None:
        now = time.monotonic()
        for session in self.sessions.values():
            if session.key == key and session.status == "pending" and session.expires > now:
                session.status = "approved" if approved else "rejected"
                if approved and session.nearby:
                    session.expires = now + SESSION_SECONDS
                return
        raise HTTPException(404, "Pairing request is no longer pending.")
