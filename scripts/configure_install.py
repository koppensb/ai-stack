import datetime, getpass, ipaddress, os, pathlib, re, secrets, shutil, subprocess, tempfile, warnings
from prepare_paiton import validate as validate_paiton
from security_settings import is_placeholder, select_llama_key, strong_secret, grafana_key, write_comfyui_auth

root = pathlib.Path('/opt/ai-stack')
source = pathlib.Path(os.environ['AI_INSTALL_SOURCE'])
path = root / '.env'
original = path.read_text()
# A minimal Compose document resolves .env syntax without evaluating required
# service variables before empty/example credentials have been generated.
result = subprocess.run(['docker', 'compose', '--env-file', str(source/'.env.example'), '--env-file', str(path), '-f', '-', 'config', '--environment'], input='services:\n  bootstrap:\n    image: busybox\n', env={'PATH': os.environ['PATH'], 'HOME': '/root'}, text=True, stdout=subprocess.PIPE, check=True).stdout
values = dict(line.split('=', 1) for line in result.splitlines() if '=' in line)


def host_san(name):
    """Validate a literal DNS name or IPv4 address before it reaches OpenSSL."""
    try:
        addr = ipaddress.ip_address(name)
    except ValueError:
        if len(name) <= 253 and all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                                    for label in name.split('.')):
            return 'DNS:' + name
    else:
        if addr.version == 4:
            return 'IP:' + name
    raise SystemExit('Public hosts must be DNS names or IPv4 addresses without a scheme, port or wildcard.')


host = (os.environ['AI_INSTALL_HOST'] or values.get('PUBLIC_IP_OR_DOMAIN', '')).lower()
if not host or host == 'localhost':
    raise SystemExit('Specify --host with the DNS name or IPv4 address of the Ubuntu machine.')
if 'AI_INSTALL_HOST_ALIASES' in os.environ:
    requested = os.environ['AI_INSTALL_HOST_ALIASES']
    aliases = [name.strip().lower() for name in requested.split(',')] if requested else []
else:
    saved = values.get('PUBLIC_ALIAS_ORIGINS', '')
    aliases = []
    for origin in saved.split(',') if saved else []:
        match = re.fullmatch(r'https://([^/:]+):8443', origin)
        if not match:
            raise SystemExit('PUBLIC_ALIAS_ORIGINS must contain comma-separated https://HOST:8443 origins.')
        aliases.append(match[1].lower())
hosts = list(dict.fromkeys([host, *aliases]))
sans = {name: host_san(name) for name in hosts}
alias_origins = ','.join(f'https://{name}:8443' for name in hosts[1:])

# Check the deployed pair before writing new names or changing credentials.
certdir = root/'config/nginx/certs'
crt, certkey = certdir/'nginx.crt', certdir/'nginx.key'
if crt.exists() != certkey.exists():
    raise SystemExit('Incomplete TLS certificate pair; restore both nginx.crt and nginx.key before continuing.')
if crt.exists():
    extensions = subprocess.check_output(['openssl', 'x509', '-in', str(crt), '-noout', '-ext', 'subjectAltName'], text=True)
    for name, san in sans.items():
        is_ip = san.startswith('IP:')
        # Trust the local leaf only for this name check. CA trust and renewal are operator-managed.
        check = subprocess.run(['openssl', 'verify', '-partial_chain', '-trusted', str(crt), '-no_check_time',
                                '-verify_ip' if is_ip else '-verify_hostname', name, str(crt)], capture_output=True)
        if ('IP Address:' if is_ip else 'DNS:') not in extensions or check.returncode:
            raise SystemExit(f'Existing {crt} does not verify for {name}. Install a certificate pair covering all public hosts and rerun.')


def choose_setting(label, choices, saved_key, option, requested):
    """Apply an explicit option, otherwise prompt or retain the Compose-resolved value."""
    allowed = ' or '.join(choices)
    saved = values[saved_key]
    if requested:
        if requested not in choices:
            raise SystemExit(f'{option} must be {allowed}.')
        print(f'{label}: {requested} (explicit installer option).')
        return requested
    if saved not in choices:
        raise SystemExit(f'Set {saved_key} to {allowed} in {path}, or pass {option}.')
    if os.environ.get('AI_INSTALL_NON_INTERACTIVE') == '1':
        print(f'{label}: {saved} (non-interactive; use {option} to change it).')
        return saved
    try:
        with open('/dev/tty', 'r') as terminal_in, open('/dev/tty', 'w') as terminal_out:
            while True:
                print(f'{label}, {allowed} [{saved}]? ',
                      end='', file=terminal_out, flush=True)
                answer = terminal_in.readline()
                if not answer:
                    raise EOFError
                choice = answer.strip().lower() or saved
                if choice in choices:
                    return choice
                print(f'Enter {allowed}.', file=terminal_out, flush=True)
    except (OSError, EOFError):
        raise SystemExit(f'A terminal is required to choose {saved_key}. Use --non-interactive for unattended installation.')


llama_source = choose_setting('llama.cpp GPU image', ('local', 'rdna-boosts'), 'LLAMA_CPP_IMAGE_SOURCE',
                              '--llama-image', os.environ.get('AI_INSTALL_LLAMA_IMAGE', ''))
requested_backend = os.environ.get('AI_INSTALL_LLAMA_BACKEND', '')
if llama_source == 'rdna-boosts':
    if requested_backend == 'vulkan':
        raise SystemExit('RDNA Boosts uses ROCm. Choose --llama-image local for Vulkan.')
    llama_backend = 'rocm'
    print('RDNA Boosts uses the published ROCm GPU image. Source revisions apply only to local builds.')
else:
    llama_backend = choose_setting('llama.cpp GPU backend', ('rocm', 'vulkan'), 'LLAMA_CPP_BACKEND',
                                   '--llama-backend', requested_backend)
profile = os.environ.get("AI_INSTALL_PAITON") or values["PAITON_PROFILE"]
revision = os.environ.get("AI_INSTALL_PAITON_REF") or values["PAITON_REF"]
requested_device = os.environ.get("AI_INSTALL_SMALL_DEVICE", "")
if profile != "off" and not requested_device:
    requested_device = "cpu"
small_device = choose_setting('Small model device', ('cpu', 'gpu'), 'LLAMA_CPP_SMALL_DEVICE',
                              '--small-device', requested_device)
validate_paiton({**values, "PAITON_PROFILE": profile, "PAITON_REF": revision,
                 "ROCM_GFX_TARGETS": os.environ["AI_INSTALL_GFX"], "LLAMA_CPP_SMALL_DEVICE": small_device})

wan_video = choose_setting('Local Unsloth Wan FP8 video generation (15.70 GB)', ('off', 'on'), 'WAN_VIDEO',
                           '--wan-video', os.environ.get('AI_INSTALL_WAN_VIDEO', ''))


def prompt_secret(name, default, empty_action):
    if os.environ.get('AI_INSTALL_NON_INTERACTIVE') == '1':
        return default
    try:
        with open('/dev/tty', 'w') as terminal:
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                entered = getpass.getpass(f'{name} (hidden; Enter to {empty_action}): ', stream=terminal)
    except (OSError, EOFError, getpass.GetPassWarning):
        raise SystemExit('A terminal is required for secret prompts. Use --non-interactive for unattended installation.')
    return entered or default

secret = root/'config/llama-cpp/api-key.txt'
old_key = secret.read_text().strip() if secret.exists() else ''
key = select_llama_key(values.get('LLAMA_CPP_API_KEY', ''), old_key)
saved_password = values.get('GRAFANA_ADMIN_PASSWORD', '')
if is_placeholder(saved_password):
    saved_password = ''
has_grafana_db = (root/'data/grafana/grafana.db').exists()
if has_grafana_db:
    print('Grafana already has a database. Enter its current admin password; this installer does not reset it.')
password = prompt_secret('GRAFANA_ADMIN_PASSWORD', saved_password,
                         'keep the saved value' if saved_password else ('leave unset' if has_grafana_db else 'generate a password'))
if has_grafana_db and not password:
    raise SystemExit('Existing Grafana database: enter the current password in .env first.')
password = password or secrets.token_hex(24)
hf_token = values.get('HF_TOKEN', '')
if is_placeholder(hf_token):
    hf_token = ''
hf_token = prompt_secret('HF_TOKEN', hf_token, 'keep the saved value' if hf_token else 'skip (optional)')
# Generate once without prompting; retain the synchronized deployment key.
strong_secret("GRAFANA_ADMIN_PASSWORD", password, 16)
# Fail before changing any credentials when an existing encrypted DB needs migration.
grafana_secret = grafana_key(root, values.get("GRAFANA_SECRET_KEY", ""))
saved_comfy_password = values.get("COMFYUI_AUTH_PASSWORD", "")
comfy_password = prompt_secret(
    "COMFYUI_AUTH_PASSWORD (minimum 24 characters)", saved_comfy_password,
    "keep the saved value" if saved_comfy_password else "generate a password",
) or secrets.token_hex(24)
strong_secret("COMFYUI_AUTH_PASSWORD", comfy_password, 24)
# Backfill newly introduced deployment variables without overwriting saved values.
# Compose parses both files, so quoted values and precedence follow Compose rules.
template_names = re.findall(r'^([A-Z][A-Z0-9_]*)=', (source/'.env.example').read_text(), re.M)
present_names = set(re.findall(r'^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=', original, re.M))
updates = {name: values[name] for name in template_names if name not in present_names}
# Open WebUI expects comma-separated model IDs. Migrate the former bundled value.
if values.get('DEFAULT_MODELS') == '["ai-stack-allround"]':
    updates['DEFAULT_MODELS'] = 'ai-stack-allround'
# Preserve existing router tuning while renaming its deployment variables.
for new_name, old_name in (
    ('LLAMA_CPP_SMALL_CTX_SIZE', 'LLAMA_CPP_IMAGE_CTX_SIZE'),
    ('LLAMA_CPP_SMALL_THREADS', 'LLAMA_CPP_IMAGE_THREADS'),
):
    if new_name not in present_names and old_name in values:
        updates[new_name] = values[old_name]
# Raise the former browser and WebUI shared-memory defaults on upgrade.
for name, previous in (('PLAYWRIGHT_SHM_SIZE', '512m'), ('OPENWEBUI_SHM_SIZE', '256m')):
    if values.get(name) == previous:
        updates[name] = '2g'
# Upgrade Small's previous bundled defaults while retaining other saved tuning.
for name in ('LLAMA_CPP_SMALL_CPU_BATCH_SIZE', 'LLAMA_CPP_SMALL_UBATCH_SIZE'):
    if values.get(name) == '512':
        updates[name] = '1024'
updates.update({'PAITON_PROFILE': profile, 'PAITON_REF': revision})
if profile != "off" or values["PAITON_PROFILE"] != "off":
    if values.get("COMPOSE_FILE", "") not in ("", "docker-compose.yml", "docker-compose.yml:compose.gpu.yml"):
        raise SystemExit("Review custom COMPOSE_FILE before switching Paiton profiles.")
    updates["COMPOSE_FILE"] = "docker-compose.yml:compose.gpu.yml" if profile != "off" else "docker-compose.yml"
updates.update({'AI_STACK_ROOT': str(root), 'PUBLIC_IP_OR_DOMAIN': host, 'PUBLIC_ALIAS_ORIGINS': alias_origins,
           'LLAMA_CPP_API_KEY': key, 'GRAFANA_ADMIN_PASSWORD': password,
           'GRAFANA_SECRET_KEY': grafana_secret, 'COMFYUI_AUTH_PASSWORD': comfy_password,
           'LLAMA_CPP_SMALL_DEVICE': small_device, 'WAN_VIDEO': wan_video,
           'LLAMA_CPP_IMAGE_SOURCE': llama_source, 'LLAMA_CPP_BACKEND': llama_backend,
           'ROCM_GFX_TARGETS': os.environ['AI_INSTALL_GFX'],
           'LLAMA_CPP_REF': os.environ['AI_INSTALL_REF'] or values['LLAMA_CPP_REF']})
# Migrate only the exact obsolete bundled image defaults; preserve custom values.
if values.get('IMAGE_GENERATION_MODEL') == 'flux2-dev-Q4_K_M.gguf' and values.get('IMAGE_SIZE') == '1104x1472':
    updates['IMAGE_SIZE'] = '1024x1024'
for image_key, previous in (
    ('IMAGE_GENERATION_MODEL', ('flux2-dev-Q4_K_M.gguf', 'qwen-image-2512-Q4_K_M.gguf', 'qwen-image-2.1-Q4_K_M.gguf')),
    ('IMAGE_EDIT_MODEL', ('qwen-image-edit-2511-Q4_K_M.gguf', 'qwen-image-2.1-Q4_K_M.gguf')),
):
    if values.get(image_key) in previous:
        updates[image_key] = 'Qwen-Image-2.1-FP8.safetensors'
updates['HF_TOKEN'] = hf_token
search_secret = values.get('SEARXNG_SECRET', '')
updates['SEARXNG_SECRET'] = (secrets.token_hex(32)
                            if not search_secret or is_placeholder(search_secret) else search_secret)
terminal_key = values.get('OPEN_TERMINAL_API_KEY', '')
updates['OPEN_TERMINAL_API_KEY'] = strong_secret('OPEN_TERMINAL_API_KEY', terminal_key or secrets.token_hex(32))
webui_secret = values.get('WEBUI_SECRET_KEY', '')
if not webui_secret and (root/'data/openwebui/webui.db').exists():
    raise SystemExit('Existing Open WebUI database: recover and set the original WEBUI_SECRET_KEY before upgrading; it must not be regenerated.')
updates['WEBUI_SECRET_KEY'] = strong_secret('WEBUI_SECRET_KEY', webui_secret or secrets.token_hex(32))
strong_secret('SEARXNG_SECRET', updates['SEARXNG_SECRET'])
# Values are written as single-quoted Compose literals, not shell code. Reject
# unsupported characters before writing so credentials cannot alter .env syntax.
for name, value in updates.items():
    if any(c in value for c in "\n\r'"):
        raise SystemExit(f'{name}: the installer does not support line breaks or single quotes.')
# Keep comments and unknown keys; collapse duplicate assignments for managed keys.
retired_keys = {'LLAMA_CPP_R9700_PATCHES', 'LLAMA_CPP_UBATCH_SIZE', 'ENABLE_EVALUATION_ARENA_MODELS'}
lines, seen = [], set()
for line in original.splitlines():
    assignment = re.match(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=', line)
    name = assignment[1] if assignment else None
    if name in retired_keys:
        continue
    if name not in updates:
        lines.append(line)
    elif name not in seen:
        lines.append(f"{name}='{updates[name]}'")
        seen.add(name)
lines.extend(f"{k}='{v}'" for k,v in updates.items() if k not in seen)
updated = '\n'.join(lines) + '\n'
# Retain this marker across interrupted installs until consumers are recreated.
if old_key and old_key != key:
    (root/'.installer-recreate-required').touch(mode=0o600)
    print('llama.cpp API key rotated. Update external API clients; managed WebUI connections are synchronized at startup.')
if updated != original:
    backup = path.with_name('.env.backup-' + datetime.datetime.now().strftime('%Y%m%d%H%M%S%f'))
    shutil.copyfile(path, backup); backup.chmod(0o600)
    temporary = path.with_name('.env.install-tmp')
    temporary.touch(mode=0o600); temporary.write_text(updated); temporary.chmod(0o600)
    temporary.replace(path)
path.chmod(0o600)
write_comfyui_auth(root, values.get('COMFYUI_AUTH_USER', 'comfyui'), comfy_password)
if not secret.exists() or old_key != key:
    secret.touch(mode=0o600); secret.chmod(0o600); secret.write_text(key + '\n')
certdir.mkdir(parents=True, exist_ok=True)
certdir.chmod(0o1777)
if not crt.exists():
    all_sans = ','.join(dict.fromkeys([*sans.values(), 'DNS:localhost', 'IP:127.0.0.1']))
    # Publish only after OpenSSL has generated both files. DNS SANs can exceed the CN length limit.
    with tempfile.TemporaryDirectory(dir=certdir) as temporary_dir:
        staging = pathlib.Path(temporary_dir)
        subprocess.run(['openssl', 'req', '-x509', '-nodes', '-newkey', 'rsa:4096', '-days', '365',
                        '-keyout', str(staging/'key'), '-out', str(staging/'cert'),
                        '-subj', '/CN=' + (host if len(host) <= 64 else 'AI Stack'),
                        '-addext', 'subjectAltName=' + all_sans], check=True)
        (staging/'key').replace(certkey)
        (staging/'cert').replace(crt)
certkey.chmod(0o600); crt.chmod(0o644)
