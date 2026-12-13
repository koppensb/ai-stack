#!/usr/bin/env python3
"""Manually download the Qwen4 BF16 N-gram table and configure Big without restarting services."""
import argparse
import configparser
import fcntl
import os
from pathlib import Path
import re
import tempfile
import time

from download_models import ImageAsset, download_image_asset


ROOT = Path('/opt/ai-stack')
REPO = 'unsloth/Qwen4-35B-A3B-GGUF'
REVISION = '93903a4ac761af2b3f55e5f42e42a5264031f542'
TABLE = 'engram/Qwen4-35B-A3B-engram-BF16.gguf_file'
ASSET = ImageAsset(TABLE, f'https://huggingface.co/{REPO}/resolve/{REVISION}/{TABLE}',
                   40960917696, 'a58ad32bc6398722fb79ea3a67f3cce6ac43888cec3842aefd0e10d52016a68f')


def configure_big(original):
    """Validate the preset, then insert only missing lines to preserve comments and other presets."""
    text = original.decode('utf-8')
    ini = configparser.ConfigParser(interpolation=None, delimiters=('=',))
    ini.read_string(text)
    if 'Big' not in ini:
        raise ValueError('Missing [Big] in the main models.ini.')
    options = dict(ini['*']) if '*' in ini else {}
    options.update(ini['Big'])
    repo = options.get('hf') or options.get('hf-repo', '')
    if repo.partition(':')[0] != REPO:
        raise ValueError(f'Expected [Big] to use {REPO}. Check the deployed models.ini.')

    additions = []
    for keys, value in (
        (('ple', 'shard', 'llama_arg_shard'), '/models/' + TABLE),
        (('override-tensor', 'ot', 'llama_arg_override_tensor'), 'per_layer_token_embd=CPU'),
    ):
        existing = [options[key] for key in keys if key in options]
        if not existing:
            additions.append(f'{keys[0]} = {value}')
        elif existing != [value]:
            raise ValueError(f'Conflicting {keys[0]} setting for [Big]. Review models.ini before retrying.')

    if not additions:
        return original
    header = re.search(r'(?m)^[ \t]*\[Big\][^\n]*\n', text)
    if not header:
        raise ValueError('Expected a separate [Big] header line in models.ini.')
    newline = '\r\n' if header.group().endswith('\r\n') else '\n'
    return (text[:header.end()] + newline.join(additions) + newline + text[header.end():]).encode()


def enable(root, plan):
    path = root / 'config/llama-cpp/models.ini'
    cache = root / 'data/llama-cpp'
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Expected a regular file at {path}. Check --root.')
    original = path.read_bytes()
    updated = configure_big(original)
    print(f'BF16 table ({ASSET.size} bytes): {cache / TABLE}', flush=True)
    print(f'[Big] in {path}: ' + ('already configured' if updated == original else 'add BF16 settings'))
    if plan:
        return

    download_image_asset(cache, ASSET)
    if updated != original:
        # A large download can outlast an operator edit. Never restore a stale snapshot.
        if path.read_bytes() != original:
            raise ValueError(f'{path} changed during download. Review it and rerun this script.')
        info = path.stat()
        backup = path.with_name(f'models.ini.bf16-{time.time_ns()}.bak')
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            staged = Path(directory) / path.name
            staged.write_bytes(updated)
            os.chown(staged, info.st_uid, info.st_gid)
            staged.chmod(info.st_mode)
            os.link(path, backup)
            staged.replace(path)
        print(f'Backup: {backup}')
    print('BF16 table verified. Recreate llama-cpp manually to apply the preset.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='Deployment root (default: /opt/ai-stack)')
    parser.add_argument('--plan', action='store_true', help='Check the preset without downloading or writing')
    args = parser.parse_args()
    root = args.root.resolve()
    if args.plan:
        return enable(root, True)
    # Serialize changes with the installer on the standard deployment.
    lock = Path('/run/lock/ai-stack-install.lock') if root == ROOT else root / '.ai-stack-bf16.lock'
    with lock.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('Installation or BF16 setup already in progress. Retry later.')
        enable(root, False)


if __name__ == '__main__':
    try:
        main()
    except configparser.Error:
        raise SystemExit('Invalid models.ini. Check section names, keys and duplicate entries.')
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
