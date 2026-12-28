"""Private Qwen Image worker. A batch uses one process, released before reply."""
import base64
import fcntl
import json
import socketserver
import threading
import time

import gpu
from runtime import Process, Server

LIMIT = 36 * 1024**2


def render(payload, engine):
    prompt = payload["prompt"]
    size = payload["size"]
    count = payload["count"]
    reference = payload.get("image_b64")
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 512 or len(prompt) > 512:
        raise ValueError("Paiton requires a prompt of 1 to 512 characters")
    if size not in ("1024x1024", "2048x2048") or (reference and size != "1024x1024"):
        raise ValueError("Unsupported Paiton image size")
    if type(count) is not int or not 1 <= count <= 8 or type(payload["seed"]) is not int:
        raise ValueError("Expected integer seed and batch size 1 to 8")
    fields = {"prompt": prompt, "size": size, "n": 1}
    route = "/v1/images/generations"
    if reference:
        route = "/v1/images/edits"
        fields["image_b64"] = reference
    with (gpu.ROOT / "device").open("a") as device:
        if not gpu.requested() or not gpu.try_lock(device, fcntl.LOCK_SH):
            raise RuntimeError("Missing ComfyUI GPU reservation")
        gpu.wait_free()
        start = time.monotonic()
        results = []
        try:
            engine.start()
            loaded = time.monotonic()
            for index in range(count):
                fields["seed"] = (payload["seed"] + index) % 2**32
                reply = json.loads(engine.request(route, fields, timeout=600))
                image = reply["data"][0]["b64_json"]
                if not base64.b64decode(image, validate=True).startswith(b"\x89PNG\r\n\x1a\n"):
                    raise RuntimeError("Expected PNG output from Qwen Image")
                results.append(image)
            finished = time.monotonic()
        finally:
            engine.stop()
            free = gpu.wait_free()
        metrics = {"image_load_seconds": loaded - start, "image_batch_seconds": finished - loaded,
                   "image_release_seconds": time.monotonic() - finished, "image_free_mib": free}
        temporary = gpu.ROOT / "last-image.tmp"
        temporary.write_text(json.dumps(metrics))
        temporary.replace(gpu.ROOT / "last-image.json")
        print(f"Released Qwen Image after {count} image(s), {free} MiB free", flush=True)
        return results


class Request(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(30)
        try:
            data = self.rfile.readline(LIMIT + 1)
            if not data:
                return  # Socket-only health probe.
            if len(data) > LIMIT:
                raise ValueError("Image input too large")
            with self.server.lock:
                result = {"images": render(json.loads(data), Process(8191))}
        except Exception as error:
            print(f"Paiton render failed ({type(error).__name__})", flush=True)
            result = {"error": "Paiton render failed; check the paiton-image service logs"}
        self.wfile.write(json.dumps(result).encode() + b"\n")


if __name__ == "__main__":
    with Server(str(gpu.ROOT / "image.sock"), Request) as server:
        server.lock = threading.Lock()
        server.serve_forever()
