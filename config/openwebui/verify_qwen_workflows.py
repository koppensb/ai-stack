"""Validate workflows against the running ComfyUI node schemas (no inference)."""
import json
import os
from urllib.request import urlopen
from start import load_workflows
from wan_video import workflow_connections


def verify(workflows, info):
    errors = []
    for prefix, encoded in workflows.items():
        if not prefix.endswith('_WORKFLOW'):
            continue
        workflow = json.loads(encoded)
        for node_id, node in workflow.items():
            kind = node['class_type']
            if kind not in info:
                errors.append(f'{prefix}/{node_id}: missing node {kind}')
                continue
            schema = info[kind].get('input', {})
            inputs = node['inputs']
            required = dict(schema.get('required', {}))
            allowed = {**required, **schema.get('optional', {})}
            # ComfyUI V3 exposes reference images as a named Autogrow group;
            # API graphs use flattened inputs such as images.image_1.
            for group, definition in list(allowed.items()):
                if definition[0] != 'COMFY_AUTOGROW_V3':
                    continue
                template = definition[1]['template']
                names = template['names']
                entry = next(value for fields in template['input'].values()
                             for value in fields.values())
                required.pop(group, None)
                allowed.pop(group)
                allowed.update({f'{group}.{name}': entry for name in names})
                for name in names[:template.get('min', 0)]:
                    required[f'{group}.{name}'] = entry
            # V3 SaveVideo exposes the codec under the selected container format.
            pending = list(allowed.items())
            while pending:
                key, definition = pending.pop()
                if definition[0] != 'COMFY_DYNAMICCOMBO_V3' or key not in inputs:
                    continue
                options = {item['key']: item['inputs'] for item in definition[1]['options']}
                if inputs[key] not in options:
                    errors.append(f'{prefix}/{node_id}: unavailable {key}={inputs[key]}')
                    continue
                for section, fields in options[inputs[key]].items():
                    for field, nested in fields.items():
                        name = f'{key}.{field}'
                        allowed[name] = nested
                        if section == 'required':
                            required[name] = nested
                        pending.append((name, nested))
            for key in required:
                if key not in inputs:
                    errors.append(f'{prefix}/{node_id}: missing input {key}')
            for key, value in inputs.items():
                if key not in allowed:
                    errors.append(f'{prefix}/{node_id}: unknown input {key}')
                    continue
                expected = allowed[key][0]
                # API-graph links are [source_node_id, output_index]; enum values
                # are checked against the running node schema when they are literals.
                if isinstance(value, list):
                    source = workflow.get(str(value[0]))
                    outputs = info.get(source['class_type'], {}).get('output', []) if source else []
                    if len(value) != 2 or not isinstance(value[1], int) or not 0 <= value[1] < len(outputs):
                        errors.append(f'{prefix}/{node_id}: invalid link for {key}')
                    elif isinstance(expected, str) and expected != '*' and outputs[value[1]] != expected:
                        errors.append(f'{prefix}/{node_id}: type mismatch for {key}')
                # The image filename is an upload placeholder until request time;
                # model filenames, by contrast, must already be available.
                elif (expected == 'COMBO' and key != 'image' and len(allowed[key]) > 1
                      and 'options' in allowed[key][1] and value not in allowed[key][1]['options']):
                    errors.append(f'{prefix}/{node_id}: unavailable {key}={value}')
                elif isinstance(expected, list) and key != 'image' and value not in expected:
                    errors.append(f'{prefix}/{node_id}: unavailable {key}={value}')
    return errors


def main():
    url = os.environ.get('COMFYUI_BASE_URL', 'http://comfyui:8188').rstrip('/').removesuffix('/api')
    with urlopen(url + '/api/object_info', timeout=30) as response:
        info = json.load(response)
    workflows = load_workflows()
    if os.environ.get('WAN_VIDEO') == 'on':
        for connection in workflow_connections():
            workflows[connection['id'] + '_WORKFLOW'] = connection['config']['workflow']
    errors = verify(workflows, info)
    if errors:
        raise SystemExit('\n'.join(errors))
    print('Configured ComfyUI node schemas, model filenames and graph connections verified. Inference requires a render.')


if __name__ == '__main__':
    main()
