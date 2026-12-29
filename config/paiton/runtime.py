"""Run only the installer-selected entrypoint, in a private network namespace."""
import http.client
import json
import os
from pathlib import Path
import select
import signal
import socketserver
import subprocess
import threading
import time


def disconnected(connection):
    """Detect a closed proxy socket even when an upload is still buffered."""
    events = select.poll()
    events.register(connection, select.POLLHUP | select.POLLERR)
    return bool(events.poll(0))


class Process:
    def __init__(self, port):
        self.port = port
        self.child = None

    def request(self, path, payload=None, timeout=5, method=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            connection.request(method or ("GET" if payload is None else "POST"), path,
                               None if payload is None else json.dumps(payload),
                               {"Content-Type": "application/json"})
            with connection.getresponse() as response:
                if response.status != 200:
                    raise RuntimeError(f"Paiton {path} returned HTTP {response.status}")
                return response.read()
        finally:
            connection.close()

    def start(self, sleep=False):
        if self.child is not None:
            raise RuntimeError("Previous Paiton process still present")
        command = json.loads(os.environ["PAITON_COMMAND"])
        env = os.environ.copy()
        if sleep:
            # Experimental. Some packaged entrypoints reject extra vLLM flags.
            command.append("--enable-sleep-mode")
            env["VLLM_SERVER_DEV_MODE"] = "1"
        seconds = int(env["PAITON_START_SECONDS"])
        self.child = subprocess.Popen(command, start_new_session=True, env=env)
        deadline = time.monotonic() + seconds
        while self.child.poll() is None:
            try:
                self.request("/health", timeout=2)
                return
            except (OSError, RuntimeError, http.client.HTTPException):
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Paiton failed readiness within {seconds} seconds")
                time.sleep(1)
        raise RuntimeError(f"Paiton exited during startup ({self.child.returncode})")

    def stop(self):
        if self.child is None:
            return
        # The launcher can start independent inference workers in its process group.
        for sig, timeout in ((signal.SIGTERM, 15), (signal.SIGKILL, 5)):
            deadline = time.monotonic() + timeout
            try:
                os.killpg(self.child.pid, sig)
                while time.monotonic() < deadline:
                    self.child.poll()
                    os.killpg(self.child.pid, 0)
                    time.sleep(0.1)
            except ProcessLookupError:
                self.child.wait(timeout=5)
                self.child = None
                return
        # A stuck child must never survive into the next request. Exiting the
        # supervisor also tears down the worker container's PID namespace.
        print("Paiton worker group did not terminate; restarting supervisor", flush=True)
        os._exit(1)


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, path, handler):
        Path(path).unlink(missing_ok=True)
        # Bound outstanding inference requests independently of the socket backlog.
        # Health, model discovery and metrics do not consume these slots.
        self.inference_slots = threading.BoundedSemaphore(self.request_queue_size)
        super().__init__(path, handler)
        # Only the matching proxy mounts this socket volume, read-only.
        os.chmod(path, 0o666)

    def run_inference(self, handler, path):
        if not self.inference_slots.acquire(blocking=False):
            return handler.send(429, {"error": {"message": "Paiton request queue full. Retry later."}})
        try:
            handler.infer(path)
        finally:
            self.inference_slots.release()

    def handle_error(self, request, client_address):
        # Never include prompts, request bodies or authentication headers in logs.
        print("Paiton socket request failed", flush=True)
