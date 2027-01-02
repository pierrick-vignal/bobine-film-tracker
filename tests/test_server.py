"""What the online server writes on the network."""

import socket
import threading
import time

import uvicorn

from repaire.server import OnePiece, Protocol


async def app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-length", b"4")]})
    await send({"type": "http.response.body", "body": b"on", "more_body": True})
    await send({"type": "http.response.body", "body": b"ce"})


def test_an_answer_leaves_in_one_piece():
    server = uvicorn.Server(uvicorn.Config(OnePiece(app), port=0, http=Protocol, lifespan="off",
                                           log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.01)
    address = server.servers[0].sockets[0].getsockname()
    try:
        with socket.create_connection(address, timeout=5) as client:
            for _ in range(2):  # the connection stays open
                client.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                answer = client.recv(65536)
                assert answer.startswith(b"HTTP/1.1 200") and answer.endswith(b"\r\n\r\nonce")
    finally:
        server.should_exit = True
