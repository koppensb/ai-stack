"""Load Unsloth's row-scaled Qwen Image 2.1 FP8 transformer into native ComfyUI."""
import comfy.sd
import folder_paths
from safetensors import safe_open
import torch


class UnslothQwenImage21FP8Loader:
    @classmethod
    def INPUT_TYPES(cls):
        files = folder_paths.get_filename_list('diffusion_models')
        model_name = 'Qwen-Image-2.1-FP8.safetensors'
        return {'required': {'unet_name': ([name for name in files if name == model_name],)}}

    RETURN_TYPES = ('MODEL',)
    FUNCTION = 'load_model'
    CATEGORY = 'loaders'

    def load_model(self, unet_name):
        path = folder_paths.get_full_path_or_raise('diffusion_models', unet_name)
        weights = {}
        with safe_open(path, framework='pt', device='cpu') as checkpoint:
            keys = set(checkpoint.keys())
            matrices = {key.removesuffix('._weight_qdata') for key in keys if key.endswith('._weight_qdata')}
            scales = {key.removesuffix('._weight_scale') for key in keys if key.endswith('._weight_scale')}
            if not matrices or matrices != scales:
                raise ValueError(f'{unet_name}: expected a row scale for every Unsloth FP8 matrix')
            for name in sorted(matrices):
                weight_key = name + '.weight'
                data = checkpoint.get_tensor(name + '._weight_qdata')
                scale = checkpoint.get_tensor(name + '._weight_scale')
                if (weight_key in keys or data.dtype != torch.float8_e4m3fn or data.ndim != 2
                        or scale.dtype != torch.float32 or scale.shape != (data.shape[0], 1)):
                    raise ValueError(f'{unet_name}: invalid row-scaled FP8 weight for {name}')
                # Unsloth scales each output row independently. Limit the FP32
                # intermediate to one matrix before handing BF16 weights to ComfyUI.
                weights[weight_key] = data.float().mul_(scale).to(torch.bfloat16)
            for key in keys:
                if not key.endswith(('._weight_qdata', '._weight_scale')):
                    weights[key] = checkpoint.get_tensor(key)

        model = comfy.sd.load_diffusion_model_state_dict(weights)
        if model is None:
            raise ValueError(f'ComfyUI could not identify the Qwen Image 2.1 transformer in {unet_name}')
        return (model,)


NODE_CLASS_MAPPINGS = {'UnslothQwenImage21FP8Loader': UnslothQwenImage21FP8Loader}
NODE_DISPLAY_NAME_MAPPINGS = {'UnslothQwenImage21FP8Loader': 'Load Unsloth Qwen Image 2.1 FP8'}
