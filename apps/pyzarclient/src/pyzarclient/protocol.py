"""Versioned, length-prefixed JSON protocol used by zarserver."""

from __future__ import annotations

import json
import struct
from typing import Any, BinaryIO, Union

VERSION = 1
MAX_MESSAGE = 1024 * 1024
MAX_PASSWORD_BYTES = 4096
MAX_PASSWORD_COMMITS = 64


def read_exact(stream: BinaryIO, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = stream.read(size - len(chunks))
        if not chunk:
            raise EOFError("connection closed before the response completed")
        chunks.extend(chunk)
    return bytes(chunks)


def read_message(stream: BinaryIO) -> dict[str, Any]:
    size = struct.unpack("!I", read_exact(stream, 4))[0]
    if not 0 < size <= MAX_MESSAGE:
        raise ValueError("invalid message length")
    message = json.loads(read_exact(stream, size))
    if not isinstance(message, dict):
        raise ValueError("invalid protocol message")
    return message


def write_message(stream: BinaryIO, message: dict[str, Any]) -> None:
    payload = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if not 0 < len(payload) <= MAX_MESSAGE:
        raise ValueError("invalid message length")
    _write_all(stream, struct.pack("!I", len(payload)) + payload)
    stream.flush()


def write_secret(stream: BinaryIO, secret: Union[bytes, bytearray]) -> None:
    if not 0 < len(secret) <= MAX_PASSWORD_BYTES:
        raise ValueError("password must contain 1 to 4096 bytes")
    _write_all(stream, struct.pack("!I", len(secret)) + secret)
    stream.flush()


def _write_all(stream: BinaryIO, data: Union[bytes, bytearray]) -> None:
    position = 0
    while position < len(data):
        written = stream.write(data[position:])
        if not isinstance(written, int) or written <= 0:
            raise OSError("connection closed while writing")
        position += written

