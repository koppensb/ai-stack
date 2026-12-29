"""Prepare pinned inference builds and record installed image identities for startup."""
import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import quote


SOURCE_REPOS = {
    'LLAMA_CPP_REF': 'ggml-org/llama.cpp',
}
SOURCE_LABEL = 'ai-stack.source.'


def github_json(url):
    return json.loads(subprocess.check_output([
        'curl', '--fail', '--silent', '--show-error', '--location', '--retry', '3',
        '--max-time', '45', url,
    ]))


def source_commit(repo, ref):
    """Resolve branches, tags (including annotated tags) and short SHAs before building."""
    if re.fullmatch(r'[0-9a-fA-F]{40}', ref):
        return ref.lower()
    api = f'https://api.github.com/repos/{repo}'
    commit = github_json(api + '/commits/' + quote(ref, safe=''))['sha']
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError(f'Invalid commit returned for {repo} at {ref!r}')
    return commit


def build_override(services):
    """Pin Small to a resolved source commit before Docker evaluates its cache."""
    key = 'LLAMA_CPP_REF'
    ref = services['llama-cpp-small']['build']['args'][key]
    commit = source_commit(SOURCE_REPOS[key], ref)
    return {'services': {'llama-cpp-small': {'build': {
        'no_cache': False, 'args': {key: commit}, 'labels': {SOURCE_LABEL + key: commit},
    }}}}


def write_json(path, data):
    fd, temporary = tempfile.mkstemp(prefix='.image-lock-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump(data, out, indent=2)
            out.write('\n')
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/opt/ai-stack'))
    parser.add_argument('--prepare-builds', action='store_true',
                        help='Resolve build revisions from the base Compose configuration before building')
    args = parser.parse_args()
    root = args.root.resolve()
    command = ['docker', 'compose', '--project-name', 'ai-stack', '--env-file', str(root/'.env'),
               '-f', str(root/'docker-compose.yml')]
    command += ['-f', str(root/'compose.gpu.yml')]
    if not args.prepare_builds and (root/'compose.install.yml').exists():
        command += ['-f', str(root/'compose.install.yml')]
    if not args.prepare_builds and (root/'compose.playwright.json').exists():
        command += ['-f', str(root/'compose.playwright.json')]
    # Match installer precedence; ambient variables must not override deployed .env.
    env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/root')}
    config = json.loads(subprocess.check_output(command + ['config', '--format', 'json'], env=env))
    if not {'paiton-chat', 'paiton-image'} <= config['services'].keys():
        raise ValueError('Prepare both Paiton workers before locking images')
    if args.prepare_builds:
        write_json(root/'compose.install.yml', build_override(config['services']))
        print('Pinned the Small source commit in compose.install.yml.')
        return
    services, inventory = {}, {}
    for name, service in config['services'].items():
        reference = service['image']
        info = json.loads(subprocess.check_output(['docker', 'image', 'inspect', reference], env=env))[0]
        # Image IDs also pin local builds without requiring a registry.
        identity = info['Id']
        if not identity.startswith('sha256:'):
            raise RuntimeError(f'No immutable image identity for {name}')
        services[name] = {'image': identity, 'pull_policy': 'never'}
        inventory[name] = {'requested_image': reference, 'image_id': identity,
                           'repo_digests': info.get('RepoDigests') or []}
        metadata = service.get('labels', {})
        if 'ai-stack.paiton.image' in metadata:
            inventory[name]['requested_image'] = metadata['ai-stack.paiton.image']
            if 'ai-stack.paiton.ref' in metadata:
                inventory[name]['launcher_commit'] = metadata['ai-stack.paiton.ref']
        labels = info['Config'].get('Labels') or {}
        commits = {key: labels[SOURCE_LABEL + key] for key in SOURCE_REPOS if SOURCE_LABEL + key in labels}
        if commits:
            inventory[name]['source_commits'] = commits
    write_json(root/'compose.image-lock.json', {'services': services})
    write_json(root/'image-inventory.json', inventory)
    print('Installed image identities locked; inventory contains no environment or credentials.')


if __name__ == '__main__':
    main()
