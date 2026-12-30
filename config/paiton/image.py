"""Private Qwen Image worker. A batch uses one process, released before reply."""
import base64
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler
import io
import json
import os
import secrets
import time

from PIL import Image, ImageOps

import gpu
from runtime import Process, Server, disconnected

LIMIT = 36 * 1024**2


def render(payload, engine, queue, connection):
    prompt = payload["prompt"]
    size = payload["size"]
    count = payload["count"]
    reference = payload.get("image_b64")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 512:
        raise ValueError("Paiton requires a prompt of 1 to 512 characters")
    if size not in ("1024x1024", "2048x2048") or (reference and size != "1024x1024"):
        raise ValueError("Unsupported Paiton image size")
    maximum = int(os.environ["PAITON_MAX_IMAGES"])
    if type(count) is not int or not 1 <= count <= maximum or type(payload["seed"]) is not int:
        raise ValueError(f"Expected integer seed and batch size 1 to {maximum}")
    timeout = int(os.environ["PAITON_IMAGE_SECONDS"])
    fields = {"prompt": prompt, "size": size, "n": 1}
    route = "/v1/images/generations"
    if reference:
        route = "/v1/images/edits"
        fields["image_b64"] = reference
    with queue.workflow(connection):
        start = time.monotonic()
        results = []
        try:
            engine.start()
            loaded = time.monotonic()
            for index in range(count):
                if disconnected(connection):
                    raise ConnectionAbortedError
                fields["seed"] = (payload["seed"] + index) % 2**32
                try:
                    reply = json.loads(engine.request(route, fields, timeout=timeout))
                    image = reply["data"][0]["b64_json"]
                    decoded = base64.b64decode(image, validate=True)
                except (KeyError, TypeError, IndexError, ValueError) as error:
                    raise RuntimeError("Invalid native Qwen reply") from error
                if not decoded.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise RuntimeError("Expected PNG output from Qwen Image")
                results.append({"b64_json": image})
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


def reference_png(data):
    """Normalize one uploaded reference without passing URLs or paths to the model."""
    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
        if image.width * image.height > 4_194_304 or getattr(image, "is_animated", False):
            raise ValueError("Expected one still image up to 4 MP")
        buffer = io.BytesIO()
        ImageOps.exif_transpose(image).convert("RGB").save(buffer, "PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def parse_edit(content_type, body):
    # Open WebUI submits OpenAI multipart edits. Qwen accepts one base64 reference.
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("ascii")
    message = BytesParser(policy=policy.default).parsebytes(header + body)
    if message.defects or message.get_content_type() != "multipart/form-data":
        raise ValueError("Invalid multipart edit")
    fields = {}
    reference = None
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name or part.is_multipart() or name in fields:
            raise ValueError("Invalid edit field")
        data = part.get_payload(decode=True)
        if name in ("image", "image[]", "image[0]") and reference is None:
            reference = data
        elif name in ("prompt", "size", "model", "n", "seed", "response_format"):
            fields[name] = data.decode("utf-8")
        else:
            raise ValueError("Unsupported edit field or multiple images")
    if not reference:
        raise ValueError("Missing reference")
    return fields, reference_png(reference)


def parse_request(edit, content_type, body):
    if edit:
        fields, reference = parse_edit(content_type, body)
    else:
        fields, reference = json.loads(body), None
    if not isinstance(fields, dict) or fields.get("model") != model_id():
        raise ValueError("Invalid image model")
    count = fields.get("n", 1)
    seed = fields.get("seed", secrets.randbits(32))
    if edit:
        count, seed = int(count), int(seed)
    return {"prompt": fields.get("prompt"), "size": fields.get("size", "1024x1024"),
            "count": count, "seed": seed, "image_b64": reference}


def model_id():
    return "paiton-qwen-" + os.environ["PAITON_IMAGE_PROFILE"]


class Request(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, result):
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, {"status": "ok"})
        if self.path == "/v1/models":
            return self.send(200, {"object": "list", "data": [
                {"id": model_id(), "object": "model", "created": 0, "owned_by": "paiton"}]})
        self.send_error(404)

    def do_POST(self):
        route = self.path.partition("?")[0]
        if route not in ("/v1/images/generations", "/v1/images/edits"):
            return self.send_error(404)
        self.server.run_inference(self, route)

    def infer(self, route):
        self.connection.settimeout(30)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= LIMIT:
                return self.send_error(413)
            with self.server.queue.turn(self.connection):
                try:
                    payload = parse_request(route == "/v1/images/edits", self.headers.get("Content-Type", ""),
                                            self.rfile.read(length))
                except (OSError, Image.DecompressionBombError, RecursionError) as error:
                    raise ValueError("Invalid image request") from error
                images = render(payload, Process(8191), self.server.queue, self.connection)
        except ValueError:
            return self.send(400, {"error": {"message": "Check model, prompt (1-512 characters), size, "
                                             "count (1-8) and single PNG/JPEG/WebP reference for edits."}})
        except ConnectionAbortedError:
            if not disconnected(self.connection):
                self.send(503, {"error": {"message": "Paiton connection aborted."}})
            return
        except TimeoutError as error:
            print(f"Paiton render timed out: {error}", flush=True)
            return self.send(503, {"error": {"message": "Paiton image queue, GPU or inference timeout."}})
        except Exception as error:
            print(f"Paiton render failed ({type(error).__name__})", flush=True)
            return self.send(503, {"error": {"message": "Paiton render failed. Check paiton-image logs."}})
        self.send(200, {"created": int(time.time()), "data": images})


if __name__ == "__main__":
    with Server("/run/ai-api/api.sock", Request, slots=8) as server:
        server.queue = gpu.ImageQueue()
        server.serve_forever()
