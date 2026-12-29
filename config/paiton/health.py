"""Check the supervisor without loading weights or running inference."""
import socket

with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(3)
    client.connect("/run/ai-api/api.sock")
    client.sendall(b"GET /health HTTP/1.0\r\n\r\n")
    if not client.makefile("rb").readline(128).startswith(b"HTTP/1.0 200 "):
        raise SystemExit("Waiting for Paiton supervisor readiness")
