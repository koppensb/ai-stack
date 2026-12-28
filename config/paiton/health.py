"""Check the supervisor without loading weights or running inference."""
import socket
import sys

role = sys.argv[1]
with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(3)
    if role == "chat":
        client.connect("/run/ai-chat/api.sock")
        client.sendall(b"GET /health HTTP/1.0\r\n\r\n")
        if not client.recv(64).startswith(b"HTTP/1.0 200 "):
            raise SystemExit("Waiting for Big readiness")
    elif role == "image":
        client.connect("/run/ai-gpu/image.sock")
    else:
        raise SystemExit("Expected chat or image")
