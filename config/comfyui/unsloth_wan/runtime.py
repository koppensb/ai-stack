"""Wan diffusion and prompt encoding with GPU-resident Unsloth FP8 weights."""
import logging

import torch
from accelerate import init_empty_weights
from diffusers import (AutoencoderKLWan, UniPCMultistepScheduler, WanImageToVideoPipeline,
                       WanPipeline, WanTransformer3DModel)
from safetensors import safe_open
from transformers import AutoTokenizer, UMT5Config, UMT5EncoderModel

from .checkpoint import transformer_weights


class FP8Linear(torch.nn.Linear):
    """Keep weights in FP8 and materialize one linear operation at a time in BF16."""
    def forward(self, inputs):
        weight = self.weight.to(inputs.dtype)
        if self.row_scale is not None:
            weight = (weight * self.row_scale).to(inputs.dtype)
        return torch.nn.functional.linear(inputs, weight, self.bias)


def load_weights(model, weights, device, shared_embedding=False):
    state = {}
    for key, weight, scale in weights:
        if weight.dtype == torch.float8_e4m3fn:
            name, field = key.rsplit('.', 1)
            layer = model.get_submodule(name)
            if field != 'weight' or type(layer) is not torch.nn.Linear:
                raise ValueError(f'Unexpected FP8 layer {name}')
            if scale is not None and tuple(scale.shape) != (weight.shape[0], 1):
                raise ValueError(f'Invalid FP8 row scales for {name}')
            with torch.device('meta'):
                linear = FP8Linear(layer.in_features, layer.out_features, bias=layer.bias is not None)
            linear.register_buffer('row_scale', scale.to(device) if scale is not None else None,
                                   persistent=False)
            model.set_submodule(name, linear)
        state[key] = weight.to(device)
    if shared_embedding:
        state['encoder.embed_tokens.weight'] = state['shared.weight']
    model.load_state_dict(state, strict=True, assign=True)
    return model.eval().to(device)


def encoder_weights(path):
    with safe_open(path, framework='pt', device='cpu') as checkpoint:
        if checkpoint.metadata().get('unsloth_format') != 'unsloth_prequant_text_encoder_state_dict_v1':
            raise ValueError('Unsupported Wan text encoder checkpoint format')
        for key in checkpoint.keys():
            yield key, checkpoint.get_tensor(key), None


def load_pipeline(root, device, image_to_video):
    with init_empty_weights(include_buffers=False):
        transformer = WanTransformer3DModel.from_config(WanTransformer3DModel.load_config(root / 'transformer'))
        encoder = UMT5EncoderModel(UMT5Config.from_pretrained(root / 'text_encoder', local_files_only=True))
    transformer = load_weights(transformer, transformer_weights(root / 'Wan2.2-TI2V-5B-FP8.pt'), device)
    encoder = load_weights(encoder, encoder_weights(root / 'Wan2.2-TI2V-5B-text_encoder-FP8.safetensors'),
                           device, shared_embedding=True)
    vae = AutoencoderKLWan.from_pretrained(root / 'vae', local_files_only=True,
                                           torch_dtype=torch.bfloat16).eval().to(device)
    vae.enable_tiling()
    pipeline_type = WanImageToVideoPipeline if image_to_video else WanPipeline
    config = WanPipeline.load_config(root, local_files_only=True)
    pipeline = pipeline_type(transformer=transformer, text_encoder=encoder, vae=vae,
                             tokenizer=AutoTokenizer.from_pretrained(root / 'tokenizer', local_files_only=True),
                             scheduler=UniPCMultistepScheduler.from_pretrained(root / 'scheduler',
                                                                              local_files_only=True),
                             expand_timesteps=config['expand_timesteps'])
    logging.info('Wan FP8 text encoder, transformer and tiled VAE on %s', device)
    return pipeline
