"""Validate file offers and stage verified uploads under server-generated paths."""

import hashlib
import re
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

MAX_FILE_BYTES = 1024**3
MAX_STORAGE_BYTES = 4 * MAX_FILE_BYTES
MAX_FILES = 100


class FileOffer(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    size: int = Field(ge=0, le=MAX_FILE_BYTES)

    @field_validator("name")
    @classmethod
    def safe_name(cls, name: str) -> str:
        stem = name.split(".", 1)[0].rstrip().upper()
        reserved = re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]", stem)
        if (
            name != name.strip(" .")
            or reserved
            or any(c in '<>:"/\\|?*' or unicodedata.category(c).startswith("C") for c in name)
            or len(name.encode("utf-8")) > 240
        ):
            raise ValueError("Use a portable filename without paths or control characters.")
        return name


class BatchOffer(BaseModel):
    files: list[FileOffer] = Field(min_length=1, max_length=20)


@dataclass
class Transfer:
    id: str
    sender: str
    name: str
    size: int
    status: str = "pending"
    sha256: str | None = None
    bytes_received: int = 0

    def view(self) -> dict:
        return {
            "id": self.id, "name": self.name, "size": self.size,
            "status": self.status, "sha256": self.sha256,
            "bytes_received": self.bytes_received,
        }


class Transfers:
    def __init__(self, storage: str):
        self.storage = Path(storage)
        self.files: dict[str, Transfer] = {}

    def offer(self, sender: str, batch: BatchOffer) -> list[dict]:
        reserved = sum(f.size for f in self.files.values() if f.status != "rejected")
        offered = sum(f.size for f in batch.files)
        if (
            offered > MAX_FILE_BYTES
            or reserved + offered > MAX_STORAGE_BYTES
            or len(self.files) + len(batch.files) > MAX_FILES
        ):
            raise HTTPException(413, "Transfer limit reached.")
        files = [
            Transfer(uuid.uuid4().hex, sender, file.name, file.size)
            for file in batch.files
        ]
        self.files.update((file.id, file) for file in files)
        return [file.view() for file in files]

    def get(self, key: str, sender: str | None = None) -> Transfer:
        file = self.files.get(key)
        if file is None or (sender is not None and file.sender != sender):
            raise HTTPException(404, "File offer not found.")
        return file

    def decide(self, key: str, approved: bool) -> None:
        file = self.get(key)
        if file.status != "pending":
            raise HTTPException(409, "This offer has already been decided.")
        file.status = "approved" if approved else "rejected"

    async def upload(self, file: Transfer, request: Request) -> dict:
        if file.status not in {"approved", "failed"}:
            raise HTTPException(409, "This file is awaiting approval, uploading or already decided.")
        expected = request.headers.get("x-content-sha256", "")
        if not re.fullmatch("[0-9a-f]{64}", expected):
            raise HTTPException(400, "A lowercase SHA-256 digest is required.")
        length = request.headers.get("content-length")
        if length is not None and length != str(file.size):
            raise HTTPException(400, "Upload size differs from the approved offer.")

        file.status = "uploading"
        file.bytes_received = 0
        path = self.storage / file.id
        created = False
        digest = hashlib.sha256()
        try:
            # Only the ready state exposes this private file to downloads.
            with path.open("xb") as output:
                created = True
                async for chunk in request.stream():
                    received = file.bytes_received + len(chunk)
                    if received > file.size:
                        raise HTTPException(413, "Upload exceeds the approved size.")
                    digest.update(chunk)
                    await run_in_threadpool(output.write, chunk)
                    file.bytes_received = received
            if file.bytes_received != file.size or digest.hexdigest() != expected:
                raise HTTPException(422, "File size or SHA-256 did not match.")
            file.sha256 = expected
            file.status = "ready"
            return file.view()
        except ClientDisconnect as exc:
            raise HTTPException(400, "Upload disconnected before verification.") from exc
        except OSError as exc:
            raise HTTPException(507, "The desktop could not store this upload.") from exc
        finally:
            if file.status != "ready":
                file.status = "failed"
                if created:
                    path.unlink(missing_ok=True)
