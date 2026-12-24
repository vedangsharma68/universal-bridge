"""Short-lived, single-use pairing invitations and approved browser sessions."""

import secrets
import time
from dataclasses import dataclass

from fastapi import HTTPException

INVITE_SECONDS = 300
SESSION_SECONDS = 1800
MAX_SESSIONS = 16


@dataclass
class Session:
    key: str
    expires: float
    status: str = "pending"

    def remaining(self) -> float:
        return max(0.0, self.expires - time.monotonic())


class Pairing:
    def __init__(self):
        self.invite = ""
        self.invite_expiry = 0.0
        self.sessions: dict[str, Session] = {}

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
        self.sessions = {
            key: session for key, session in self.sessions.items()
            if session.expires > now
        }
        if len(self.sessions) >= MAX_SESSIONS:
            raise HTTPException(429, "Too many active pairing requests.")
        self.invite_expiry = 0
        session = Session(secrets.token_hex(16), now + SESSION_SECONDS)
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
        for session in self.sessions.values():
            if session.key == key and session.status == "pending" and session.expires > time.monotonic():
                session.status = "approved" if approved else "rejected"
                return
        raise HTTPException(404, "Pairing request is no longer pending.")
