"""ComfyUI entry point for the optional local Wan 2.2 FP8 pipelines."""
import logging
import os
import time
from pathlib import Path

import folder_paths
import torch
from comfy import model_management as mm
from comfy.utils import ProgressBar

from .vaapi import WanCreateVideoVAAPI

MODEL = 'Wan2.2-TI2V-5B-FP8'


class UnslothWanVideo:
    CATEGORY = 'video/Wan'
    FUNCTION = 'generate'
    RETURN_TYPES = ('IMAGE',)

    @classmethod
    def INPUT_TYPES(cls):
        root = Path(folder_paths.models_dir) / 'diffusers' / MODEL
        return {'required': {
            'model': ([MODEL] if (root / 'model_index.json').is_file() else [],),
            'prompt': ('STRING', {'multiline': True}),
            'negative_prompt': ('STRING', {'multiline': True}),
            'width': ('INT', {'default': 1280, 'min': 32, 'max': 4096, 'step': 2}),
            'height': ('INT', {'default': 704, 'min': 32, 'max': 4096, 'step': 2}),
            'length': ('INT', {'default': 49, 'min': 1, 'max': 1025, 'step': 4}),
            'seed': ('INT', {'default': 1, 'min': 0, 'max': 0xffffffffffffffff,
                             'control_after_generate': True}),
            'steps': ('INT', {'default': 50, 'min': 1, 'max': 1000}),
            'cfg': ('FLOAT', {'default': 5.0, 'min': 1.0, 'max': 30.0}),
        }, 'optional': {'start_image': ('IMAGE',), 'gpu_output': ('BOOLEAN', {'default': False})}}

    @torch.inference_mode()
    def generate(self, model, prompt, negative_prompt, width, height, length, seed, steps, cfg,
                 start_image=None, gpu_output=False):
        from .runtime import load_pipeline

        device = mm.get_torch_device()
        if device.type != 'cuda' or not torch.version.hip:
            raise RuntimeError('Wan FP8 requires an active ROCm GPU.')
        if model != MODEL:
            raise ValueError(f'Unsupported Wan model {model!r}. Select {MODEL!r}.')
        if not (32 <= width <= 4096 and 32 <= height <= 4096) or width % 2 or height % 2:
            raise ValueError(f'Invalid Wan video size {width}x{height}. Use even dimensions from 32 to 4096.')
        # The Wan patch grid needs multiples of 32. Keep the requested MP4 size.
        pad_w, pad_h = -width % 32, -height % 32
        left, top = pad_w // 2, pad_h // 2
        render_width, render_height = width + pad_w, height + pad_h
        if pad_w or pad_h:
            logging.info('Wan FP8 rendering %dx%d for a %dx%d video', render_width, render_height, width, height)
        mm.unload_all_models()
        mm.soft_empty_cache(force=True)
        # Allow the coordinator to release an idle chat model before loading Wan.
        reserve = float(os.environ.get('WAN_RESERVE_VRAM_MB', '20480')) * 1024**2
        deadline = time.monotonic() + 15
        while torch.cuda.mem_get_info(device)[0] < reserve and time.monotonic() < deadline:
            mm.throw_exception_if_processing_interrupted()
            time.sleep(0.5)

        pipeline = load_pipeline(Path(folder_paths.models_dir) / 'diffusers' / model, device,
                                 image_to_video=start_image is not None)
        progress = ProgressBar(steps)

        def after_step(pipe, step, timestep, tensors):
            mm.throw_exception_if_processing_interrupted()
            progress.update_absolute(step + 1)
            return tensors

        inputs = {}
        if start_image is not None:
            image = start_image[:1, :, :, :3].permute(0, 3, 1, 2).to(device)
            if pad_w or pad_h:
                image = pipeline.video_processor.resize(image, height=height, width=width)
                image = torch.nn.functional.pad(image, (left, pad_w - left, top, pad_h - top), mode='replicate')
            inputs['image'] = image
        # WebUI may request seconds * fps frames. Wan uses 4n+1 internally.
        frames = pipeline(prompt=prompt, negative_prompt=negative_prompt, width=render_width, height=render_height,
                          num_frames=1 + 4 * ((length + 2) // 4), num_inference_steps=steps,
                          guidance_scale=cfg, generator=torch.Generator(device=device).manual_seed(seed),
                          callback_on_step_end=after_step, output_type='pt', **inputs).frames
        video = frames[0, :length, :, top:top + height, left:left + width]
        images = video.permute(0, 2, 3, 1)
        if gpu_output:
            return (images,)
        return (images.to(device='cpu', dtype=torch.float32),)


NODE_CLASS_MAPPINGS = {'UnslothWanVideo': UnslothWanVideo, 'WanCreateVideoVAAPI': WanCreateVideoVAAPI}
NODE_DISPLAY_NAME_MAPPINGS = {'UnslothWanVideo': 'Unsloth Wan 2.2 FP8 (ROCm)',
                              'WanCreateVideoVAAPI': 'Create Wan Video (H.264 VAAPI)'}
