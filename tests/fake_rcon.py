"""An in-process RCON server for tests."""

import socket
import struct
import threading
from typing import Callable

from mcbuild.rcon import AUTH_FAILED_ID, TYPE_AUTH, TYPE_COMMAND, TYPE_RESPONSE, encode_packet


def _recv_exact(conn: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = conn.recv(count - len(data))
        if not chunk:
            raise ConnectionError("client closed")
        data += chunk
    return data


class FakeRconServer:
    """Accepts one client at a time and answers commands with ``handler``."""

    def __init__(self, password: str, handler: Callable[[str], str]) -> None:
        self.password = password
        self.handler = handler
        self.received: list[str] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> "FakeRconServer":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._listener.close()
        self._thread.join(timeout=2)

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            with conn:
                try:
                    self._handle(conn)
                except (ConnectionError, OSError):
                    pass

    def _handle(self, conn: socket.socket) -> None:
        while True:
            (length,) = struct.unpack("<i", _recv_exact(conn, 4))
            payload = _recv_exact(conn, length)
            packet_id, packet_type = struct.unpack("<ii", payload[:8])
            body = payload[8:-2].decode("utf-8")
            if packet_type == TYPE_AUTH:
                reply_id = packet_id if body == self.password else AUTH_FAILED_ID
                conn.sendall(encode_packet(reply_id, TYPE_COMMAND, ""))
            else:
                self.received.append(body)
                conn.sendall(encode_packet(packet_id, TYPE_RESPONSE, self.handler(body)))
