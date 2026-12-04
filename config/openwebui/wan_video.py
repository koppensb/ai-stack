"""Provision the two optional local Wan video connections after WebUI initializes."""
import asyncio
import fcntl
import json
import os
import sys
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent
STATE = 'ai_stack.wan_video_v1'
CONNECTIONS = 'videos.connections'
ENABLED = 'video_generation.enable'
URL = 'http://comfyui:8188'


def workflow_connections():
    """Read both API graphs and verify that every WebUI mapping targets a real input."""
    for mode in ('text', 'image'):
        stem = f'wan22_{mode}_to_video'
        graph = json.loads((DIRECTORY / f'{stem}.json').read_text())
        fields = [('prompt', 'text', '6'), ('seed', 'seed', '3'), ('fps', 'fps', '57'),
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


async def apply(config):
    # The installer and the first-admin bootstrap can overlap within the container.
    with open('/tmp/ai-stack-wan-video.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        await configure(config, os.environ.get('WAN_VIDEO', 'off'))


if __name__ == '__main__':
    sys.path.insert(0, '/app/backend')
    from open_webui.models.config import Config
    asyncio.run(apply(Config))
