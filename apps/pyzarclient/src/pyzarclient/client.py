"""TLS, authentication, and request handling for the zarserver protocol."""

from __future__ import annotations

import getpass
import json
import re
import socket
import ssl
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Iterable, Optional

from . import protocol

_USERNAME = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
_TRANSFER_ID = re.compile(r"[0-9a-fA-F]{32}\Z")
_COMMIT_ID = re.compile(r"[0-9a-fA-F]{8}\Z")


@dataclass(frozen=True)
class Config:
    address: str
    tls_ca: Path
    tls_server_name: str
    username: str
    password_file: Optional[Path] = None
    timeout_seconds: int = 30
    retry_count: int = 3
    retry_delay_ms: int = 100

    @classmethod
    def load(cls, path: Path, overrides: dict[str, Any]) -> Config:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError as error:
            raise ValueError(f"cannot read config {path}: {error}") from error
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid config JSON: {error}") from error
        if not isinstance(data, dict):
            raise ValueError("config must be an object")
        values = {**data, **{key: value for key, value in overrides.items() if value is not None}}
        required = ("address", "tls_ca", "tls_server_name", "username")
        if any(not isinstance(values.get(key), str) or not values[key] for key in required):
            raise ValueError("config requires address, tls_ca, tls_server_name, and username")
        if not _USERNAME.fullmatch(values["username"]):
            raise ValueError("invalid username")
        for key, default in (
            ("timeout_seconds", 30),
            ("retry_count", 3),
            ("retry_delay_ms", 100),
        ):
            value = values.get(key, default)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{key} must be an integer")
            values[key] = value
        if (
            values["timeout_seconds"] <= 0
            or not 0 <= values["retry_count"] <= 8
            or not 0 <= values["retry_delay_ms"] <= 60_000
        ):
            raise ValueError("invalid timeout or retry settings")
        password_file = values.get("password_file")
        if password_file is not None and not isinstance(password_file, str):
            raise ValueError("password_file must be a path")
        return cls(
            address=values["address"],
            tls_ca=Path(values["tls_ca"]),
            tls_server_name=values["tls_server_name"],
            username=values["username"],
            password_file=Path(password_file) if password_file else None,
            timeout_seconds=values["timeout_seconds"],
            retry_count=values["retry_count"],
            retry_delay_ms=values["retry_delay_ms"],
        )


def read_password_file(path: Path, maximum: int = 4096) -> bytearray:
    try:
        with path.open("rb") as source:
            password = bytearray(source.read(maximum + 1))
    except OSError as error:
        raise ValueError(f"cannot read password file {path}: {error}") from error
    if not 0 < len(password) <= maximum:
        password.clear()
        raise ValueError(f"password file must contain 1 to {maximum} bytes")
    return password


def _read_socket_exact(sock: ssl.SSLSocket, length: int) -> bytes:
    result = bytearray()
    while len(result) < length:
        part = sock.recv(length - len(result))
        if not part:
            raise EOFError("connection closed during authentication")
        result.extend(part)
    return bytes(result)


def _address(value: str) -> tuple[str, int]:
    if value.startswith("["):
        closing = value.find("]")
        if closing < 0 or value[closing + 1 : closing + 2] != ":":
            raise ValueError("address must be host:port or [IPv6]:port")
        host, port = value[1:closing], value[closing + 2 :]
    else:
        host, separator, port = value.rpartition(":")
        if not separator:
            raise ValueError("address must be host:port")
    try:
        port_number = int(port)
    except ValueError as error:
        raise ValueError("address port must be an integer") from error
    if not host or not 1 <= port_number <= 65535:
        raise ValueError("invalid server address")
    return host, port_number


class Client:
    def __init__(self, config: Config, password: bytearray, sock: ssl.SSLSocket):
        self.config = config
        self.password = password
        self.socket = sock
        self.stream: BinaryIO = sock.makefile("rwb", buffering=0)
        self.capabilities: set[str] = set()

    @classmethod
    def connect(cls, config: Config) -> Client:
        if config.password_file is None:
            import sys

            if not sys.stdin.isatty():
                raise ValueError("interactive password entry requires a terminal")
            password = bytearray(getpass.getpass("Login password: ").encode("utf-8"))
            if not 0 < len(password) <= 256:
                password.clear()
                raise ValueError("password must contain 1 to 256 bytes")
        else:
            password = read_password_file(config.password_file, 256)
        raw: Optional[socket.socket] = None
        sock: Optional[ssl.SSLSocket] = None
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.verify_mode = ssl.CERT_REQUIRED
            context.check_hostname = True
            context.load_verify_locations(cafile=str(config.tls_ca))
            raw = socket.create_connection(_address(config.address), config.timeout_seconds)
            raw.settimeout(config.timeout_seconds)
            sock = context.wrap_socket(raw, server_hostname=config.tls_server_name)
            client = cls(config, password, sock)
            client._authenticate()
            return client
        except Exception:
            if sock is not None:
                sock.close()
            elif raw is not None:
                raw.close()
            password.clear()
            raise

    def _authenticate(self) -> None:
        username = self.config.username.encode("utf-8")
        if not _USERNAME.fullmatch(self.config.username) or not 0 < len(self.password) <= 256:
            raise ValueError("invalid authentication credentials")
        self.socket.sendall(
            b"ZARAUT01"
            + struct.pack("!HH", len(username), len(self.password))
            + username
            + self.password
        )
        response = _read_socket_exact(self.socket, 9)
        if response[:8] != b"ZARRES01" or response[8] != 0:
            raise PermissionError("authentication failed")

    def close(self) -> None:
        try:
            self.stream.close()
        finally:
            self.socket.close()
            self.password.clear()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, _exception_type: Any, _exception: Any, _traceback: Any) -> None:
        self.close()

    def _response(self, request_id: int) -> Any:
        response = protocol.read_message(self.stream)
        if set(response) != {"version", "id", "result", "error"}:
            raise ValueError("invalid server response")
        if response["version"] != protocol.VERSION or response["id"] != request_id:
            raise ValueError("invalid server response")
        result, error = response["result"], response["error"]
        if (result is None) == (error is None):
            raise ValueError("invalid server response")
        if error is not None:
            if not isinstance(error, dict) or set(error) != {"code", "message"}:
                raise ValueError("invalid server error response")
            raise RuntimeError(f"{error['code']}: {error['message']}")
        return result

    def _send_request(self, operation: str, parameters: Any, request_id: int) -> None:
        protocol.write_message(
            self.stream,
            {
                "version": protocol.VERSION,
                "id": request_id,
                "operation": operation,
                "parameters": parameters,
            },
        )

    def negotiate(self, capabilities: Iterable[str]) -> set[str]:
        requested = list(dict.fromkeys(capabilities))
        self._send_request("hello", {"capabilities": requested}, 1)
        result = self._response(1)
        if not isinstance(result, dict) or not isinstance(result.get("capabilities"), list):
            raise ValueError("invalid capability response")
        negotiated = result["capabilities"]
        if any(not isinstance(value, str) for value in negotiated):
            raise ValueError("invalid capability response")
        missing = set(requested) - set(negotiated)
        if missing:
            raise RuntimeError(f"server did not negotiate required capabilities: {', '.join(sorted(missing))}")
        self.capabilities = set(negotiated)
        return self.capabilities

    def request(
        self,
        operation: str,
        parameters: Any,
        *,
        passwords: Optional[tuple[Optional[bytearray], list[tuple[str, bytearray]]]] = None,
        new_password: Optional[bytearray] = None,
        password_exchange: bool = False,
        request_id: int = 2,
    ) -> Any:
        self._send_request(operation, parameters, request_id)
        result = self._response(request_id)
        if passwords is None and not password_exchange and new_password is None:
            return result
        if result != {"send_passwords": True}:
            raise ValueError("invalid password exchange response")
        if passwords is not None:
            default, commits = passwords
            if default is not None:
                protocol.write_secret(self.stream, default)
            for _, password in commits:
                protocol.write_secret(self.stream, password)
        if new_password is not None:
            protocol.write_secret(self.stream, new_password)
        return self._response(request_id)

    def reconnect(self, capability: str, operation: str, transfer_id: str) -> Client:
        reconnect_password = bytearray(self.password)
        try:
            client = Client.connect_with_password(self.config, reconnect_password)
        finally:
            reconnect_password.clear()
        try:
            client.negotiate([capability])
            result = client.request(
                f"{operation}-attach",
                {"transfer_id": transfer_id},
                request_id=3,
            )
            if result != {"attached": True}:
                raise ValueError("invalid transfer attachment")
        except Exception:
            client.close()
            raise
        return client

    @classmethod
    def connect_with_password(cls, config: Config, password: bytearray) -> Client:
        password = bytearray(password)
        raw: Optional[socket.socket] = None
        sock: Optional[ssl.SSLSocket] = None
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.verify_mode = ssl.CERT_REQUIRED
            context.check_hostname = True
            context.load_verify_locations(cafile=str(config.tls_ca))
            raw = socket.create_connection(_address(config.address), config.timeout_seconds)
            raw.settimeout(config.timeout_seconds)
            sock = context.wrap_socket(raw, server_hostname=config.tls_server_name)
            client = cls(config, password, sock)
            client._authenticate()
        except Exception:
            if sock is not None:
                sock.close()
            elif raw is not None:
                raw.close()
            password.clear()
            raise
        return client


def archive_passwords(
    default_file: Optional[Path], overrides: list[str]
) -> tuple[
    Optional[dict[str, Any]],
    tuple[Optional[bytearray], list[tuple[str, bytearray]]],
]:
    if len(overrides) > protocol.MAX_PASSWORD_COMMITS:
        raise ValueError("too many commit passwords")
    default = read_password_file(default_file) if default_file else None
    commits: list[tuple[str, bytearray]] = []
    seen: set[str] = set()
    try:
        for item in overrides:
            commit_id, separator, filename = item.partition("=")
            if not separator or not _COMMIT_ID.fullmatch(commit_id) or not filename:
                raise ValueError("password options must use COMMIT_ID=FILE")
            commit_id = commit_id.lower()
            if commit_id in seen:
                raise ValueError("duplicate commit password")
            seen.add(commit_id)
            commits.append((commit_id, read_password_file(Path(filename))))
    except Exception:
        if default is not None:
            default.clear()
        for _, password in commits:
            password.clear()
        raise
    manifest = None
    if default is not None or commits:
        manifest = {"default": default is not None, "commits": [item[0] for item in commits]}
    return manifest, (default, commits)


def transfer_id(result: Any) -> str:
    value = result.get("transfer_id") if isinstance(result, dict) else None
    if not isinstance(value, str) or not _TRANSFER_ID.fullmatch(value):
        raise ValueError("invalid transfer ID")
    if result.get("stream") != "ZARREC01":
        raise ValueError("invalid transfer response")
    return value

