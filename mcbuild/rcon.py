"""Minimal Minecraft RCON client (Source RCON protocol over TCP)."""

import socket
import struct
from types import TracebackType
from typing import Sequence

TYPE_RESPONSE = 0
TYPE_COMMAND = 2
TYPE_AUTH = 3
AUTH_FAILED_ID = -1
MAX_COMMAND_BYTES = 1446  # server-side limit on a request payload
MIN_PACKET, MAX_PACKET = 10, 8192
DEFAULT_TIMEOUT = 15.0
# Commands in flight at once. Minecraft's RCON reads one packet per network read and
# drops anything sent behind it, closing the connection, so it must stay at 1.
PIPELINE_WINDOW = 1


class RconError(Exception):
    """Raised on connection or protocol problems."""


class RconAuthError(RconError):
    """Raised when the server rejects the password."""


def encode_packet(packet_id: int, packet_type: int, body: str) -> bytes:
    payload = struct.pack("<ii", packet_id, packet_type) + body.encode("utf-8") + b"\x00\x00"
    return struct.pack("<i", len(payload)) + payload


def decode_payload(payload: bytes) -> tuple[int, int, str]:
    packet_id, packet_type = struct.unpack("<ii", payload[:8])
    return packet_id, packet_type, payload[8:-2].decode("utf-8", errors="replace")


class RconClient:
    """Use as a context manager: ``with RconClient(host, port, password) as rcon``."""

    def __init__(self, host: str, port: int, password: str, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._address = (host, port)
        self._password = password
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._last_id = 0

    def __enter__(self) -> "RconClient":
        self.connect()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()

    def connect(self) -> None:
        host, port = self._address
        try:
            self._sock = socket.create_connection(self._address, timeout=self._timeout)
        except OSError as error:
            raise RconError(f"cannot reach RCON at {host}:{port}: {error}") from error
        self._send(TYPE_AUTH, self._password)
        packet_id, _, _ = self._read()
        if packet_id == AUTH_FAILED_ID:
            self.close()
            raise RconAuthError("the server rejected the RCON password")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def command(self, text: str) -> str:
        """Run one server command and return its text response."""
        return self.command_many([text])[0]

    def command_many(self, texts: Sequence[str], window: int = PIPELINE_WINDOW) -> list[str]:
        """Run several commands, sending up to ``window`` before reading the replies.

        The server answers in order, so this is much faster than one at a time
        and gives the same results.
        """
        for text in texts:
            if "\n" in text or "\r" in text:
                raise RconError("commands must be a single line")
            if len(text.encode("utf-8")) > MAX_COMMAND_BYTES:
                raise RconError(f"command is longer than {MAX_COMMAND_BYTES} bytes")
        replies: list[str] = []
        for start in range(0, len(texts), max(1, window)):
            ids = [self._send(TYPE_COMMAND, text) for text in texts[start:start + window]]
            found: dict[int, str] = {}
            while len(found) < len(ids):
                packet_id, _, body = self._read()
                if packet_id in ids and packet_id not in found:
                    found[packet_id] = body
            replies.extend(found[request_id] for request_id in ids)
        return replies

    def _send(self, packet_type: int, body: str) -> int:
        if self._sock is None:
            raise RconError("not connected")
        self._last_id += 1
        try:
            self._sock.sendall(encode_packet(self._last_id, packet_type, body))
        except OSError as error:
            raise RconError(f"RCON send failed: {error}") from error
        return self._last_id

    def _read(self) -> tuple[int, int, str]:
        (length,) = struct.unpack("<i", self._recv_exact(4))
        if not MIN_PACKET <= length <= MAX_PACKET:
            raise RconError(f"unexpected RCON packet length {length}")
        return decode_payload(self._recv_exact(length))

    def _recv_exact(self, count: int) -> bytes:
        if self._sock is None:
            raise RconError("not connected")
        chunks: list[bytes] = []
        remaining = count
        while remaining > 0:
            try:
                chunk = self._sock.recv(remaining)
            except OSError as error:
                raise RconError(f"RCON read failed: {error}") from error
            if not chunk:
                raise RconError("the server closed the RCON connection")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
