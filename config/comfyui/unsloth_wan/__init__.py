"""ComfyUI entry point for the optional local Wan 2.2 FP8 pipelines."""
import os
import time
from pathlib import Path

import folder_paths
import torch
from comfy import model_management as mm
from comfy.utils import ProgressBar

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
            'width': ('INT', {'default': 1280, 'min': 32, 'max': 4096, 'step': 32}),
            'height': ('INT', {'default': 704, 'min': 32, 'max': 4096, 'step': 32}),
            'length': ('INT', {'default': 49, 'min': 1, 'max': 1025, 'step': 4}),
            'seed': ('INT', {'default': 1, 'min': 0, 'max': 0xffffffffffffffff,
                             'control_after_generate': True}),
            'steps': ('INT', {'default': 20, 'min': 1, 'max': 1000}),
            'cfg': ('FLOAT', {'default': 5.0, 'min': 1.0, 'max': 30.0}),
        }, 'optional': {'start_image': ('IMAGE',)}}

    @torch.inference_mode()
    def generate(self, model, prompt, negative_prompt, width, height, length, seed, steps, cfg,
                 start_image=None):
        from .runtime import load_pipeline

        device = mm.get_torch_device()
        if device.type != 'cuda' or not torch.version.hip:
            raise RuntimeError('Wan FP8 requires an active ROCm GPU.')
        if model != MODEL or width % 32 or height % 32:
            raise ValueError('Wan FP8 requires the installed model and dimensions divisible by 32.')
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
            inputs['image'] = start_image[:1, :, :, :3].permute(0, 3, 1, 2).to(device)
        # WebUI may request seconds * fps frames. Wan uses 4n+1 internally.
        frames = pipeline(prompt=prompt, negative_prompt=negative_prompt, width=width, height=height,
                          num_frames=1 + 4 * ((length + 2) // 4), num_inference_steps=steps,
                          guidance_scale=cfg, generator=torch.Generator(device=device).manual_seed(seed),
                          callback_on_step_end=after_step, output_type='pt', **inputs).frames
        return (frames[0, :length].permute(0, 2, 3, 1).to(device='cpu', dtype=torch.float32),)


NODE_CLASS_MAPPINGS = {'UnslothWanVideo': UnslothWanVideo}
NODE_DISPLAY_NAME_MAPPINGS = {'UnslothWanVideo': 'Unsloth Wan 2.2 FP8 (ROCm)'}
