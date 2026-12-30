"""Record installed image identities for startup."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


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
    args = parser.parse_args()
    root = args.root.resolve()
    command = ['docker', 'compose', '--project-name', 'ai-stack', '--env-file', str(root/'.env'),
               '-f', str(root/'docker-compose.yml')]
    command += ['-f', str(root/'compose.gpu.yml')]
    if (root/'compose.playwright.json').exists():
        command += ['-f', str(root/'compose.playwright.json')]
    # Match installer precedence; ambient variables must not override deployed .env.
    env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', '/root')}
    config = json.loads(subprocess.check_output(command + ['config', '--format', 'json'], env=env))
    if not {'paiton-chat', 'paiton-image'} <= config['services'].keys():
        raise ValueError('Prepare both Paiton workers before locking images')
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
            if 'ai-stack.paiton.model' in metadata:
                inventory[name]['model'] = metadata['ai-stack.paiton.model']
            if 'ai-stack.paiton.ref' in metadata:
                inventory[name]['launcher_commit'] = metadata['ai-stack.paiton.ref']
    # Terminals starts its own containers outside Compose. Pin the pre-pulled
    # worker by repository digest, which remains a valid Docker image reference.
    worker = config["services"]["terminals"]["environment"]["TERMINALS_IMAGE"]
    info = json.loads(subprocess.check_output(["docker", "image", "inspect", worker], env=env))[0]
    repository = worker.rsplit(":", 1)[0]
    digest = next((item for item in info.get("RepoDigests") or []
                   if item.startswith(repository + "@sha256:")), None)
    if not digest:
        raise RuntimeError("The pre-pulled Open Terminal worker has no matching registry digest")
    services["terminals"]["environment"] = {"TERMINALS_IMAGE": digest}
    inventory["open-terminal"] = {"requested_image": worker, "image_id": info["Id"],
                                  "repo_digests": [digest]}
    write_json(root/'compose.image-lock.json', {'services': services})
    write_json(root/'image-inventory.json', inventory)
    print('Installed image identities locked; inventory contains no environment or credentials.')


if __name__ == '__main__':
    main()
