#!/usr/bin/env python3
"""Prefetch every llama.cpp preset and the configured ComfyUI model assets.

Uses `llama download` in each selected router image, sharing its LLAMA_CACHE.
No inference or GPU model loading is performed. Credentials stay in Compose.
"""
import argparse
import configparser
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess


@dataclass(frozen=True)
class ImageAsset:
    path: str
    url: str
    size: int
    sha256: str

    def matches(self, path):
        if not path.is_file() or path.stat().st_size != self.size:
            return False
        digest = hashlib.sha256()
        with path.open('rb') as data:
            for block in iter(lambda: data.read(4 * 1024 * 1024), b''):
                digest.update(block)
        return digest.hexdigest() == self.sha256


# Immutable Hub revisions and the size and SHA-256 from each Git LFS pointer.
QWEN_REPOSITORY = ('https://huggingface.co/unsloth/Qwen-Image-2.1-FP8/resolve/'
                   'db2bfe9028a3c1f486833be12f3a928e5f4a1286/')
QWEN_MODEL = 'Qwen-Image-2.1-FP8.safetensors'
QWEN_ENCODER = 'Qwen-Image-2.1-text_encoder-FP8.safetensors'
IMAGE_ASSETS = (
    ImageAsset('diffusion_models/' + QWEN_MODEL, QWEN_REPOSITORY + QWEN_MODEL,
               7122877560, '70e151cfbedd37de7f4a11bda8f58180965c85f4960584c3d10acff599fcd205'),
    ImageAsset('text_encoders/' + QWEN_ENCODER, QWEN_REPOSITORY + QWEN_ENCODER,
               9394530592, '0a1e217ea5a327c77cf4c58ee2ec4b15dabdd55cc4ffa6d999085865e70db3df'),
    ImageAsset('vae/qwen_image_2.1_vae_bf16.safetensors',
               'https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/'
               '8150226f50722886a275fa08e7b1fdf961732502/vae/qwen_image_2.1_vae_bf16.safetensors',
               675509688, 'bb21f7473051e1ac368515dd3f2e15cd44d7a11748ee8823e1ddca3e4876b7c9'),
)


WAN_REPOSITORY = ('https://huggingface.co/unsloth/Wan2.2-TI2V-5B-FP8/resolve/'
                  '78dce9f849d0bda6fd9c5f174240a76cb295fa09/')
WAN_ASSETS = tuple(
    ImageAsset('diffusers/Wan2.2-TI2V-5B-FP8/' + name, WAN_REPOSITORY + name, size, digest)
    for name, size, digest in (
        ('Wan2.2-TI2V-5B-FP8.pt', 5119620358,
         '2b656233f7adcbd5cbbec8a249271a920dd9da32cecfba6709c3c1d9ec2469fe'),
        ('Wan2.2-TI2V-5B-text_encoder-FP8.safetensors', 7738005608,
         '5da032a8c7caaccd5e0e927c683e13934f2992233175fa6ff7d8f9be9c418d80'),
        ('vae/diffusion_pytorch_model.safetensors', 2818777808,
         '62cd18f19438e35b32ac63020e2852f566e9b02f46b6cdbd87972a356e3c6f4b'),
        ('model_index.json', 499,
         '6a72faeb564b0e894aea8fc4ef27241106eb739e8584e869b61589a65473add7'),
        ('scheduler/scheduler_config.json', 820,
         '571a3eed68bcd943a61b9fea8efa9e141472216ada59f928c8b5128ce24b32e0'),
        ('text_encoder/config.json', 855,
         'a2bcb24699f6c009a2427432bdd483ef8b2b42a712abc9503759cdc77d171f07'),
        ('tokenizer/special_tokens_map.json', 7079,
         '456b58fd240a06c743a7c2cf8008bec501240d68ebd1fc4018ea569505fea270'),
        ('tokenizer/spiece.model', 4548313,
         'e3909a67b780650b35cf529ac782ad2b6b26e6d1f849d3fbb6a872905f452458'),
        ('tokenizer/tokenizer.json', 16837459,
         '20a46ac256746594ed7e1e3ef733b83fbc5a6f0922aa7480eda961743de080ef'),
        ('tokenizer/tokenizer_config.json', 61758,
         '1d8d2a216bf8e70ac15b7ddcea566c4dd0433c024b39a58ca5e4c66bd78defbd'),
        ('transformer/config.json', 495,
         'dc00d9866e72cf77db6b531aaa33be4dc7148fef9338442bd0ae9181f7075e9b'),
        ('vae/config.json', 1701,
         'd996c340fe9a7df5d7371f76a7d8d6956f6c98256080074d8434fa5eeac11360'),
    )
)


def comfy_assets(video):
    if video not in ('on', 'off'):
        raise ValueError('WAN_VIDEO must be on or off.')
    return IMAGE_ASSETS + WAN_ASSETS if video == 'on' else IMAGE_ASSETS


def download_image_asset(directory, asset):
    target = directory / asset.path
    target.parent.mkdir(parents=True, exist_ok=True)
    if asset.matches(target):
        print('Verified existing: ' + asset.path, flush=True)
        return
    partial = target.with_name(target.name + '.part')
    http_options = []
    while True:
        offset = partial.stat().st_size if partial.exists() else 0
        if offset >= asset.size:
            if asset.matches(partial):
                partial.replace(target)
                return
            partial.unlink()
            offset = 0
        print(f'Downloading {asset.path} from byte {offset}', flush=True)
        result = subprocess.run(['curl', *http_options, '--fail', '--location', '--retry', '5',
                                 '--continue-at', '-', '--output', str(partial), asset.url])
        if result.returncode in (16, 92) and not http_options:
            # A fresh curl process recalculates the Range from bytes already on disk.
            print(f'curl error {result.returncode} for {asset.path}; retrying with HTTP/1.1.', flush=True)
            http_options = ['--http1.1']
            continue
        if offset and result.returncode == 33:  # Server refused the requested range.
            partial.unlink(missing_ok=True)
            continue
        if result.returncode:
            raise SystemExit(f'Download failed for {asset.path} (curl exit {result.returncode}). '
                             'Rerun the same command to resume any saved .part file.')
        if asset.matches(partial):
            partial.replace(target)
            return
        partial.unlink(missing_ok=True)
        if not offset:
            raise ValueError(f'Size or SHA-256 mismatch for {asset.path}; download was discarded.')


def download_image_models(directory, assets):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    # Manual prefetch and the installer share partial files in the same model tree.
    with (directory / '.ai-stack-download.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for asset in assets:
            download_image_asset(directory, asset)


def flag(value):
    return str(value).strip().lower() in {'true', '1', 'yes', 'on'}


def chat_plan(path):
    parser = configparser.ConfigParser(interpolation=None, delimiters=('=',), strict=True)
    with open(path) as handle:
        parser.read_file(handle)
    # The router uses [*] as shared defaults; ConfigParser does not merge it itself.
    defaults = dict(parser['*']) if parser.has_section('*') else {}
    plan = []
    for name in parser.sections():
        if name == '*':
            continue
        options = {**defaults, **dict(parser[name])}
        repo = options.get('hf') or options.get('hf-repo')
        model = options.get('model')
        url = options.get('model-url')
        if repo:
            args = ['--hf-repo', repo]
            if options.get('hf-file'):
                args += ['--hf-file', options['hf-file']]
        elif url:
            args = ['--model-url', url]
            if model:
                args += ['--model', model]
        elif model:
            args = ['--model', model]
        else:
            raise ValueError(f'Preset {name!r} needs hf, hf-repo, model-url or model; refusing to skip it.')
        # Ask llama download to include MTP assets required by the inference preset.
        if 'draft-mtp' in options.get('spec-type', '').split(','):
            args += ['--mtp']
        if flag(options.get('no-mmproj', False)) or options.get('mmproj-auto', '').lower() == 'false':
            args += ['--no-mmproj']
        plan.append((name, args))
        draft_repo = options.get('spec-draft-hf') or options.get('hf-repo-draft')
        draft_model = options.get('spec-draft-model') or options.get('model-draft')
        if draft_repo:
            draft = ['--hf-repo', draft_repo]
            if draft_model:
                draft += ['--hf-file', draft_model]
            plan.append((name + ' (draft)', draft))
        elif draft_model:
            plan.append((name + ' (local draft)', ['--model', draft_model]))
    if not plan:
        raise ValueError('No chat models are defined in models.ini.')
    return plan


def compose_command(root):
    command = ['docker', 'compose', '--project-name', 'ai-stack', '--env-file', str(root/'.env'),
               '-f', str(root/'docker-compose.yml')]
    if (root/'compose.gpu.yml').exists():
        command += ['-f', str(root/'compose.gpu.yml')]
    if (root/'compose.install.yml').exists():
        command += ['-f', str(root/'compose.install.yml')]
    if (root/'compose.image-lock.json').exists():
        command += ['-f', str(root/'compose.image-lock.json')]
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--plan', action='store_true', help='Show the model plan without Docker or downloads')
    parser.add_argument('--wan-video', choices=('on', 'off'), help='Include optional weights in the offline --plan')
    parser.add_argument('--paiton', choices=('off', 'chat', 'original', 'turbo'), help='Preview an installer profile')
    args = parser.parse_args()
    if args.paiton and not args.plan:
        parser.error('--paiton applies only to --plan; use the installer to prepare Paiton')
    if args.wan_video and not args.plan:
        parser.error('--wan-video applies only to --plan; downloads follow the deployment setting')
    root = args.root.resolve()
    plan = [(service, name, flags)
            for service in ('llama-cpp', 'llama-cpp-small')
            for name, flags in chat_plan(root/f'config/{service}/models.ini')]
    if args.plan:
        if args.paiton not in (None, 'off'):
            print('Big: Paiton Muse-Glimmer 1.5 30B and DFlash2 (installer --download-only)')
            if args.paiton != 'chat':
                print('Paiton Qwen-Image-2.1 ' + args.paiton + ' (installer --download-only)')
            plan = [entry for entry in plan if entry[0] != 'llama-cpp']
        for service, name, _ in plan:
            print('Chat model: ' + name, flush=True)
        for asset in comfy_assets(args.wan_video or 'off'):
            print(f'{asset.path}: {asset.size} bytes, SHA-256 {asset.sha256}\n  {asset.url}', flush=True)
        return
    command = compose_command(root)
    # Avoid exported host variables silently overriding the deployment .env.
    env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/root')}
    # Resolve configuration privately, using exactly the same interpolation as Compose.
    config = json.loads(subprocess.check_output(command + ['config', '--format', 'json'], env=env))
    image_env = config['services']['openwebui']['environment']
    assets = comfy_assets(image_env.get('WAN_VIDEO', 'off'))
    if 'paiton-chat' in config['services']:
        plan = [entry for entry in plan if entry[0] != 'llama-cpp']
    profile = image_env.get('PAITON_IMAGE_MODEL')
    model = f'paiton-qwen-{profile}' if profile else QWEN_MODEL
    expected = {'IMAGE_GENERATION_MODEL': model, 'IMAGE_EDIT_MODEL': model}
    for key, value in expected.items():
        if image_env.get(key) != value:
            raise ValueError(f'{key} does not match the bundled Qwen workflows; update .env and the download manifest together.')
    # Prefetch into the same bind mount/cache that llama-server uses at runtime.
    # --no-deps prevents startup of the stack; no service ports are published.
    for service, name, download_args in plan:
        print('Downloading/checking ' + name, flush=True)
        # The published image keeps its tools in /app. Forward model arguments
        # as positional parameters so the shell never interprets preset values.
        subprocess.run(command + ['run', '--rm', '--no-deps', '-T', '--entrypoint', '/bin/sh',
                                  service, '-ec', 'export PATH="$PATH:/app"; exec llama download "$@"',
                                  'llama-download', *download_args], env=env, check=True)
    volumes = config['services']['comfyui']['volumes']
    models = next(v['source'] for v in volumes if v['target'] == '/opt/ComfyUI/models')
    download_image_models(models, assets)
    print('All configured model downloads completed. Models enter VRAM only when requested.')


if __name__ == '__main__':
    main()
