import socket

import pytest

from fake_rcon import FakeRconServer
from mcbuild.rcon import (
    MAX_COMMAND_BYTES, TYPE_COMMAND, RconAuthError, RconClient, RconError, decode_payload,
    encode_packet,
)


def test_packet_round_trips_through_encode_and_decode():
    packet = encode_packet(7, TYPE_COMMAND, "list")
    assert int.from_bytes(packet[:4], "little") == len(packet) - 4
    assert decode_payload(packet[4:]) == (7, TYPE_COMMAND, "list")


def test_command_returns_the_server_response():
    with FakeRconServer("secret", lambda command: f"ran {command}") as server:
        with RconClient("127.0.0.1", server.port, "secret") as rcon:
            assert rcon.command("list") == "ran list"
            assert rcon.command("say hi") == "ran say hi"
        assert server.received == ["list", "say hi"]


def test_wrong_password_raises_auth_error():
    with FakeRconServer("secret", lambda command: "") as server:
        with pytest.raises(RconAuthError):
            RconClient("127.0.0.1", server.port, "wrong").connect()


def test_unreachable_server_raises_rcon_error():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        free_port = listener.getsockname()[1]
    with pytest.raises(RconError, match="cannot reach RCON"):
        RconClient("127.0.0.1", free_port, "secret", timeout=1).connect()


def test_multiline_and_oversized_commands_are_refused_before_sending():
    with FakeRconServer("secret", lambda command: "") as server:
        with RconClient("127.0.0.1", server.port, "secret") as rcon:
            with pytest.raises(RconError, match="single line"):
                rcon.command("say hi\nstop")
            with pytest.raises(RconError, match="longer than"):
                rcon.command("x" * (MAX_COMMAND_BYTES + 1))
        assert server.received == []


def test_command_without_connection_raises():
    with pytest.raises(RconError, match="not connected"):
        RconClient("127.0.0.1", 1, "secret").command("list")


def test_server_closing_the_connection_raises():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        client = RconClient("127.0.0.1", listener.getsockname()[1], "secret", timeout=2)
        with pytest.raises(RconError):
            sock = socket.create_connection(listener.getsockname())
            sock.close()
            conn, _ = listener.accept()
            conn.close()
            client._sock = socket.create_connection(listener.getsockname())
            accepted, _ = listener.accept()
            accepted.close()
            client.command("list")
        client.close()
