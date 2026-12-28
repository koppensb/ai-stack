"""ComfyUI adapter for the offline Qwen Image worker and Open WebUI uploads."""
import base64
import io
import json
import os
import socket

import numpy as np
from PIL import Image
import torch


class PaitonImage:
    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "render"
    CATEGORY = "AI Stack"

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "prompt": ("STRING", {"multiline": True}),
            "width": ("INT", {"default": 1024, "min": 1024, "max": 2048, "step": 1024}),
            "height": ("INT", {"default": 1024, "min": 1024, "max": 2048, "step": 1024}),
            "seed": ("INT", {"default": 0, "min": 0, "max": 2**64 - 1}),
            "batch_size": ("INT", {"default": 1, "min": 1, "max": 8}),
        }, "optional": {"reference": ("IMAGE",)}}

    def render(self, prompt, width, height, seed, batch_size, reference=None):
        if not prompt.strip() or len(prompt) > 512:
            raise ValueError("Paiton requires a prompt of 1 to 512 characters")
        if width != height or width not in (1024, 2048):
            raise ValueError("Paiton requires 1024x1024 or 2048x2048")
        payload = {"prompt": prompt, "size": f"{width}x{height}", "seed": seed, "count": batch_size}
        if reference is not None:
            if width != 1024 or len(reference) != 1 or reference.shape[1] * reference.shape[2] > 4194304:
                raise ValueError("Edits require one reference up to 4194304 pixels and 1024x1024 output")
            data = io.BytesIO()
            pixels = reference[0].detach().cpu().numpy()
            Image.fromarray(np.clip(pixels * 255, 0, 255).round().astype(np.uint8)).save(data, format="PNG")
            payload["image_b64"] = base64.b64encode(data.getvalue()).decode()
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(1000 + 600 * batch_size)
            client.connect("/run/ai-gpu/image.sock")
            client.sendall(json.dumps(payload).encode() + b"\n")
            with client.makefile("rb") as stream:
                result = json.loads(stream.readline())
        if "error" in result:
            raise RuntimeError(result["error"])
        images = []
        for encoded in result["images"]:
            with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as image:
                images.append(torch.from_numpy(np.array(image.convert("RGB"), dtype=np.float32) / 255))
        return (torch.stack(images),)


NODE_CLASS_MAPPINGS = {"AIStackPaitonImage": PaitonImage} if os.getenv("PAITON_IMAGE_MODEL") else {}
