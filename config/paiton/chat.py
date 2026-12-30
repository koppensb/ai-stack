"""Authenticated Big API and GPU scheduler. vLLM itself has loopback only."""
import contextlib
import fcntl
import hmac
import http.client
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

import gpu
from runtime import Process, Server, disconnected


# Retain compatibility with the last generated Muse override during upgrades.
BACKEND_MODEL = os.environ.get("PAITON_BACKEND_MODEL", "glimmer")


class Scheduler:
    def __init__(self):
        self.engine = Process(8000)
        self.condition = threading.Condition()
        self.state = "starting"
        self.active = self.waiting = 0
        self.sleep = os.environ["PAITON_HANDOFF"] == "sleep"
        self.wait_seconds = int(os.environ["PAITON_CHAT_WAIT_SECONDS"])
        self.idle_seconds = int(os.environ["PAITON_CHAT_IDLE_SECONDS"])
        self.metrics = {"cold_starts_total": 0, "sleep_fallbacks_total": 0,
                        "load_seconds": 0, "release_seconds": 0, "free_mib": 0}

    def transition(self, state):
        with self.condition:
            if self.state != state:
                print(f"Big state: {self.state} -> {state}", flush=True)
                self.state = state
            self.condition.notify_all()

    @contextlib.contextmanager
    def chat(self, connection):
        with self.condition, gpu.waiting_chat():
            deadline = time.monotonic() + self.wait_seconds
            self.waiting += 1
            try:
                while True:
                    if disconnected(connection):
                        raise ConnectionAbortedError
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Big unavailable during GPU handoff")
                    if self.state == "ready" and not gpu.requested():
                        break
                    self.condition.wait(min(remaining, 1))
                self.active += 1
            finally:
                self.waiting -= 1
        try:
            yield
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()

    def fallback(self):
        self.metrics["sleep_fallbacks_total"] += 1
        print("Sleep mode unavailable; switching to process restart", flush=True)
        self.sleep = False
        self.engine.stop()

    def resume(self):
        start = time.monotonic()
        self.transition("loading")
        gpu.wait_free()
        if self.engine.child:
            try:
                self.engine.request("/wake_up", method="POST", timeout=120)
                if json.loads(self.engine.request("/is_sleeping"))["is_sleeping"] is not False:
                    raise RuntimeError("Wake not confirmed")
                self.engine.request("/health")
            except Exception:
                self.fallback()
                gpu.wait_free()
        if not self.engine.child:
            try:
                self.engine.start(sleep=self.sleep)
            except Exception:
                if not self.sleep:
                    raise
                self.fallback()
                gpu.wait_free()
                self.engine.start()
            self.metrics["cold_starts_total"] += 1
        names = {m["id"] for m in json.loads(self.engine.request("/v1/models"))["data"]}
        if BACKEND_MODEL not in names:
            raise RuntimeError(f"Expected {BACKEND_MODEL} in Paiton /v1/models")
        self.metrics["load_seconds"] = time.monotonic() - start
        self.transition("ready")

    def release(self):
        self.transition("draining")
        with self.condition:
            while self.active and gpu.requested():
                self.condition.wait(0.25)
            # The image client may have left or timed out during a long stream.
            if not gpu.requested():
                self.transition("ready")
                return False
        start = time.monotonic()
        free = None
        if self.sleep:
            try:
                self.engine.request("/sleep?level=1", method="POST", timeout=120)
                if json.loads(self.engine.request("/is_sleeping"))["is_sleeping"] is not True:
                    raise RuntimeError("Sleep not confirmed")
                free = gpu.wait_free()
            except Exception:
                self.fallback()
        else:
            self.engine.stop()
        self.metrics["free_mib"] = gpu.wait_free() if free is None else free
        self.metrics["release_seconds"] = time.monotonic() - start
        self.transition("media")
        return True

    def run(self):
        with (gpu.ROOT / "device").open("a") as device:
            while True:
                if gpu.requested() or not gpu.try_lock(device):
                    self.transition("media")
                    time.sleep(0.1)
                    continue
                self.resume()
                while True:
                    if self.engine.child.poll() is not None:
                        raise RuntimeError("Big exited unexpectedly")
                    if gpu.requested() and self.release():
                        break
                    time.sleep(0.1)
                fcntl.flock(device, fcntl.LOCK_UN)

    def report(self):
        values = {**self.metrics, "active": self.active, "waiting": self.waiting,
                  "ready": int(self.state == "ready"), "media": int(self.state == "media")}
        try:
            last = json.loads((gpu.ROOT / "last-image.json").read_text())
            for key in ("image_load_seconds", "image_batch_seconds", "image_release_seconds", "image_free_mib"):
                values[key] = float(last[key])
        except (OSError, KeyError, TypeError, ValueError):
            pass
        result = "".join(f"ai_paiton_{name} {value}\n" for name, value in values.items())
        if self.state == "ready":
            try:
                result += self.engine.request("/metrics", timeout=1).decode()
            except (OSError, RuntimeError, http.client.HTTPException):
                pass
        return result.encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, data, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        if hmac.compare_digest(self.headers.get("Authorization", "").encode(), self.server.auth):
            return True
        self.send(401, {"error": {"message": "Invalid API key"}})
        return False

    def do_GET(self):
        scheduler = self.server.scheduler
        path = urlsplit(self.path).path
        if path == "/health":
            ready = scheduler.state in ("ready", "media", "draining")
            return self.send(200 if ready else 503, {"status": scheduler.state})
        if not self.authorized():
            return
        if path in ("/v1/models", "/models"):
            return self.send(200, {"object": "list", "data": [
                {"id": "Big", "object": "model", "owned_by": "paiton", "created": 0}]})
        if path == "/metrics":
            return self.send(200, scheduler.report(), "text/plain; version=0.0.4")
        self.send(404, {"error": {"message": "Unsupported API route"}})

    def do_POST(self):
        if not self.authorized():
            return
        path = urlsplit(self.path).path
        if path not in ("/v1/chat/completions", "/v1/completions", "/v1/responses"):
            return self.send(404, {"error": {"message": "Unsupported API route"}})
        self.server.run_inference(self, path)

    def infer(self, path):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 64 * 1024**2:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or body.get("model") != "Big":
                raise ValueError
        except (ValueError, RecursionError):
            return self.send(400, {"error": {"message": "Expected JSON for model Big (max 64 MiB)"}})
        body["model"] = BACKEND_MODEL
        # Older clients may still send llama.cpp's cache flag. Paiton manages
        # prefix caching server-side and its drafter rejects even zero min_p.
        body.pop("cache_prompt", None)
        if body.get("min_p") == 0:
            del body["min_p"]
        started = False
        try:
            scheduler = self.server.scheduler
            with scheduler.chat(self.connection):
                connection = http.client.HTTPConnection("127.0.0.1", scheduler.engine.port,
                                                        timeout=scheduler.idle_seconds)
                with contextlib.closing(connection):
                    connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
                    with connection.getresponse() as response:
                        kind = response.getheader("Content-Type", "application/json")
                        if kind.startswith("text/event-stream"):
                            self.send_response(response.status)
                            self.send_header("Content-Type", kind)
                            self.end_headers()
                            started = True
                            for line in response:
                                if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                                    line = b"data: " + self.alias(line[5:]) + b"\n"
                                self.wfile.write(line)
                        else:
                            data = response.read()
                            started = True
                            self.send(response.status, self.alias(data), kind)
        except (OSError, http.client.HTTPException):
            if not started and not disconnected(self.connection):
                self.send(503, {"error": {"message": "Big unavailable, retry after GPU handoff"}})

    @staticmethod
    def alias(data):
        try:
            obj = json.loads(data)
        except ValueError:
            return data
        if isinstance(obj, dict) and obj.get("model") == BACKEND_MODEL:
            obj["model"] = "Big"
            return json.dumps(obj).encode()
        return data


if __name__ == "__main__":
    key = Path("/run/secrets/paiton_api_key").read_bytes().strip()
    if not key:
        raise SystemExit("Missing Big API key")
    with Server("/run/ai-api/api.sock", Handler, slots=16) as server:
        server.auth = b"Bearer " + key
        server.scheduler = Scheduler()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        server.scheduler.run()
