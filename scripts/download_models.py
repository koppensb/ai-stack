#!/usr/bin/env python3
"""Prefetch Small. prepare_paiton.py handles both GPU models before image locking."""
import argparse
import configparser
import os
from pathlib import Path
import subprocess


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
               '-f', str(root/'docker-compose.yml'), '-f', str(root/'compose.gpu.yml')]
    if (root/'compose.install.yml').exists():
        command += ['-f', str(root/'compose.install.yml')]
    if (root/'compose.image-lock.json').exists():
        command += ['-f', str(root/'compose.image-lock.json')]
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--plan', action='store_true', help='Show the model plan without Docker or downloads')
    parser.add_argument('--paiton', choices=('turbo', 'original'), help='Image profile for --plan only')
    args = parser.parse_args()
    if args.paiton and not args.plan:
        parser.error('--paiton applies only to --plan')
    root = args.root.resolve()
    plan = chat_plan(root/'config/llama-cpp-small/models.ini')
    if args.plan:
        print('Big: Paiton Muse Glimmer 1.5 30B (weights selected during installation)')
        print('Image generation and editing: Paiton Qwen Image 2.1', args.paiton or 'turbo')
        for name, flags in plan:
            print(name, *flags)
        return
    command = compose_command(root)
    env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/root')}
    for name, flags in plan:
        print('Downloading/checking ' + name, flush=True)
        subprocess.run(command + ['run', '--rm', '--no-deps', '--pull', 'never', '-T',
                                  '--entrypoint', 'llama', 'llama-cpp-small', 'download', *flags],
                       env=env, check=True)


if __name__ == '__main__':
    main()
