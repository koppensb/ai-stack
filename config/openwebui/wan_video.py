"""Provision the two optional local Wan video connections after WebUI initializes."""
import asyncio
import fcntl
import hashlib
import json
import os
import sys
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent
STATE = 'ai_stack.wan_video_v1'
CONNECTIONS = 'videos.connections'
ENABLED = 'video_generation.enable'
URL = 'http://comfyui:8188'
LEGACY_GRAPHS = {
    # Known bundled FP16, GGUF and FP8 graphs from earlier workflow defaults.
    'ai-stack-wan22-text': {
        'ad4f8fed3bc4835066bcf4e64f469ded76f9f18469aa1f857cfdafb21b69a25f': '1280x704',
        '4daf3ad871dacb339d0acf119563ed3f80650f17678774adf293aca8f48c2c44': '1280x704',
        '527723b6fbc24c1009d0251803d7b425352cac9d9ea21869566a9e21551b8c22': '1280x704',
        '467485a399f1d32c6381b5c0342dc0c4e128333b92ebe40ba81f0ab160ffdc75': '1280x704',
        'bbc310c944d9818e5172b5c927d98d8c625979ebec58e2249cc36cb42d410369': '640x352',
        'd0c1ecd66defaf0d5d918a54636991be1cd95b8af9a9aecfa93f2f33a6386a68': '1280x704',
    },
    'ai-stack-wan22-image': {
        '8d2b080348edf8938cd6a3ab535431f85a5d6bcc873b5596130fb30b70820cbc': '1280x704',
        '273667bf07812633d7422269e843cbc5216644baab8c1061cd05f30ef4995e49': '1280x704',
        '8c25be9a6ae54f0b4d95cd20ac70bbd7904ed80780d92652ad5a7d922cf29137': '1280x704',
        'c5f2d5dadbf21ce10c13dd4e768e4f849457a07fa2142ac1f63105f9ee144bcc': '1280x704',
        '85c905f1f21f953482c80c881d28c29626ddeb68429a6efa0ae80f03f75bf8bd': '640x352',
        'ce88da39ab89b406016924d0d9b190364a0c5122febe8223f4cd0044a5ff0218': '1280x704',
    },
}


def workflow_connections():
    """Read both API graphs and verify that every WebUI mapping targets a real input."""
    for mode in ('text', 'image'):
        stem = f'wan22_{mode}_to_video'
        graph = json.loads((DIRECTORY / f'{stem}.json').read_text())
        fields = [('prompt', 'prompt', '55'), ('seed', 'seed', '55'), ('fps', 'fps', '57'),
                  ('width', 'width', '55'), ('height', 'height', '55'), ('length', 'length', '55')]
        if mode == 'image':
            fields.append(('image', 'image', '56'))
        nodes = []
        for field, key, node in fields:
            if key not in graph[node]['inputs']:
                raise ValueError(f'Invalid {stem} mapping: {node}.{key}')
            nodes.append({'type': field, 'key': key, 'node_ids': [node]})
        yield {
            'id': f'ai-stack-wan22-{mode}', 'name': f'Wan 2.2 · {mode.title()} to Video',
            'type': 'comfyui', 'url': URL, 'key': '',
            'config': {'enable': True, 'access_grants': [], 'model_ids': [], 'auth_type': 'none',
                       'size': '1280x704', 'seconds': 2, 'fps': 24,
                       'workflow': json.dumps(graph), 'nodes': nodes},
        }


async def configure(config, mode):
    if mode not in ('on', 'off'):
        raise ValueError('WAN_VIDEO must be on or off.')
    previous = await config.get(STATE)
    if mode == (previous or {}).get('mode', 'off'):
        return
    records = list(await config.get(CONNECTIONS) or [])
    state = {'mode': mode}
    updates = {}
    saved_flags = {}
    templates = list(workflow_connections())
    ids = {item['id'] for item in templates}
    other_enabled = {item['id'] for item in records
                     if item['id'] not in ids and item.get('config', {}).get('enable', True)}
    for template in templates:
        connection_id = template['id']
        matches = [item for item in records if item.get('id') == connection_id]
        if not matches:
            if mode == 'on':
                records.append(template)
            continue
        if (len(matches) != 1 or previous is None or matches[0].get('type') != 'comfyui'
                or matches[0].get('url') != URL):
            raise ValueError(f'Video connection ID conflict: {connection_id}. Review the existing connection.')
        settings = matches[0]['config']
        saved_flags[connection_id] = settings.get('enable', True)
        settings['enable'] = mode == 'on' and previous.get('saved_flags', {}).get(connection_id, True)
    if mode == 'on':
        state['previously_enabled'] = bool(await config.get(ENABLED))
        state['other_enabled'] = sorted(other_enabled)
        updates[ENABLED] = True
    else:
        state['saved_flags'] = saved_flags
        # Restore the former global switch unless another provider was added or
        # enabled while Wan was in use. Its admin may now rely on that switch.
        if not previous['previously_enabled'] and other_enabled.issubset(previous['other_enabled']):
            updates[ENABLED] = False
    # The marker and both records commit together. Ordinary boots retain admin edits.
    updates.update({CONNECTIONS: records, STATE: state})
    await config.upsert(updates)
    for key, expected in updates.items():
        if await config.get(key) != expected:
            raise RuntimeError(f'Could not persist {key}. Check Open WebUI persistent configuration.')


async def migrate_render_defaults(config):
    """Upgrade only the original bundled graphs, including those already enabled."""
    marker = 'ai_stack.wan_50_steps_v1'
    if await config.get(marker):
        return
    records = await config.get(CONNECTIONS) or []
    templates = {entry['id']: entry['config'] for entry in workflow_connections()}
    changed = False
    for entry in records:
        key = entry.get('id')
        if key not in templates or entry.get('url') != URL or entry.get('type') != 'comfyui':
            continue
        settings = entry['config']
        graph = settings.get('workflow')
        if isinstance(graph, str):
            try:
                graph = json.loads(graph)
            except ValueError:
                continue
        canonical = json.dumps(graph, sort_keys=True, separators=(',', ':')).encode()
        previous_size = LEGACY_GRAPHS[key].get(hashlib.sha256(canonical).hexdigest())
        if previous_size is None:
            continue
        nodes = templates[key]['nodes']
        old_inputs = {'prompt': {'key': 'text', 'node_ids': ['6']}, 'seed': {'node_ids': ['3']}}
        old_nodes = [{**n, **old_inputs.get(n['type'], {})} for n in nodes]
        expected_nodes = nodes if graph.get('55', {}).get('class_type') == 'UnslothWanVideo' else old_nodes
        if settings.get('nodes', expected_nodes) != expected_nodes:
            continue
        settings['nodes'] = nodes
        settings['workflow'] = templates[key]['workflow']
        if settings.get('size') == previous_size:
            settings['size'] = templates[key]['size']
        changed = True
    if changed:
        await config.upsert({CONNECTIONS: records})
        if await config.get(CONNECTIONS) != records:
            raise RuntimeError('Wan workflow migration did not persist; safe to retry.')
    await config.upsert({marker: True})


async def apply(config):
    # The installer and the first-admin bootstrap can overlap within the container.
    with open('/tmp/ai-stack-wan-video.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        mode = os.environ.get('WAN_VIDEO', 'off')
        await configure(config, mode)
        if mode == 'on':
            await migrate_render_defaults(config)


if __name__ == '__main__':
    sys.path.insert(0, '/app/backend')
    from open_webui.models.config import Config
    asyncio.run(apply(Config))
