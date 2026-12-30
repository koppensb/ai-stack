import datetime, getpass, ipaddress, os, pathlib, re, secrets, shutil, subprocess, tempfile, warnings
from compose_settings import read_settings
from prepare_paiton import validate as validate_paiton
from security_settings import is_placeholder, select_paiton_key, strong_secret, grafana_key

root = pathlib.Path('/opt/ai-stack')
source = pathlib.Path(os.environ['AI_INSTALL_SOURCE'])
path = root / '.env'
original = path.read_text()
values = read_settings(source/'.env.example', path)
present_names = set(re.findall(r'^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=', original, re.M))
renamed = {
    'LLAMA_CPP_API_KEY': 'PAITON_API_KEY',
    'OPEN_TERMINAL_API_KEY': 'TERMINALS_API_KEY',
    'PAITON_PROFILE': 'PAITON_IMAGE_PROFILE',
    'PAITON_WEIGHTS': 'PAITON_CHAT_WEIGHTS',
    'PAITON_CONTEXT': 'PAITON_CHAT_CONTEXT',
    'PAITON_VISION': 'PAITON_CHAT_VISION',
    'PAITON_PARALLEL': 'PAITON_CHAT_PARALLEL',
}


def saved_setting(previous):
    """A template default must never shadow a saved value under its former name."""
    current = renamed[previous]
    legacy = values.get(previous, '')
    if not legacy:
        return values[current]
    if current in present_names and values[current] and values[current] != legacy:
        raise SystemExit(f"Conflicting {previous} and {current} in .env. Keep only the intended value.")
    return legacy


def trusted_network():
    value = os.environ.get("AI_INSTALL_TRUSTED_NETWORK") or values.get("BOOTSTRAP_NETWORK")
    if not value and os.environ.get("AI_INSTALL_NON_INTERACTIVE") != "1":
        try:
            with open("/dev/tty", "w") as out, open("/dev/tty") as terminal:
                print("Trusted network for first WebUI signup (CIDR, e.g. 192.168.1.0/24): ",
                      end="", flush=True, file=out)
                value = terminal.readline().strip()
        except OSError:
            pass
    try:
        if not value or "/" not in value or "%" in value:
            raise ValueError
        network = ipaddress.ip_network(value, strict=True)
        if not network.prefixlen or network.is_multicast or network.is_unspecified:
            raise ValueError
    except ValueError:
        raise SystemExit("Set --trusted-network to one IPv4 or IPv6 network with a nonzero CIDR prefix.")
    return str(network)


network = trusted_network()
for setting in ("ENABLE_SIGNUP", "CLOSE_SIGNUP_AFTER_BOOTSTRAP"):
    if values[setting].lower() not in ("true", "false"):
        raise SystemExit(f"{setting} must be true or false.")
if not values["OPEN_TERMINAL_ACCESS_GROUP"].strip():
    raise SystemExit("OPEN_TERMINAL_ACCESS_GROUP must not be empty.")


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


# Upgrade the legacy disabled and chat-only profiles to the default image model.
saved_profile = saved_setting("PAITON_PROFILE")
profile = os.environ.get("AI_INSTALL_PAITON") or ("turbo" if saved_profile in ("off", "chat") else saved_profile)
# Previous releases required a SHA for every installation. Migrate those
# mandatory pins once. Explicit pins in the new schema remain available for rollback.
revision = os.environ.get("AI_INSTALL_PAITON_REF")
if not revision:
    revision = (values["PAITON_REF"] or "latest") if "PAITON_CHAT_MODEL" in present_names else "latest"
    if revision == "latest" and values["PAITON_REF"] not in ("", "latest"):
        print("Migrating the previous mandatory Paiton commit to latest for installer updates.")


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

secret = root/'secrets/paiton-api-key.txt'
legacy_secret = root/'config/llama-cpp/api-key.txt'
file_key = secret.read_text().strip() if secret.exists() else ''
legacy_key = legacy_secret.read_text().strip() if legacy_secret.exists() else ''
key = select_paiton_key(values['PAITON_API_KEY'], values.get('LLAMA_CPP_API_KEY', ''), file_key, legacy_key)
terminal_key = saved_setting('OPEN_TERMINAL_API_KEY')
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
# Backfill newly introduced deployment variables without overwriting saved values.
# Compose parses both files, so quoted values and precedence follow Compose rules.
template_names = re.findall(r'^([A-Z][A-Z0-9_]*)=', (source/'.env.example').read_text(), re.M)
updates = {name: values[name] for name in template_names if name not in present_names}
# Open WebUI expects comma-separated model IDs. Migrate the former bundled value.
default_ids = [item.strip() for item in values['DEFAULT_MODELS'].split(',')]
if values['DEFAULT_MODELS'] == '["ai-stack-allround"]':
    updates['DEFAULT_MODELS'] = 'ai-stack-allround'
elif 'Small' in default_ids:
    if 'ai-stack-allround' not in default_ids:
        default_ids[default_ids.index('Small')] = 'ai-stack-allround'
    updates['DEFAULT_MODELS'] = ','.join(item for item in default_ids if item != 'Small')
for old_name, new_name in renamed.items():
    if new_name.startswith('PAITON_CHAT_') and old_name in present_names:
        updates[new_name] = saved_setting(old_name)
# Preserve existing router tuning while renaming its deployment variables.
for new_name, old_name in (
    ('PAITON_CHAT_PARALLEL', 'LLAMA_CPP_PARALLEL'),
    ('PAITON_SHM_SIZE', 'LLAMA_CPP_SHM_SIZE'),
):
    if new_name not in present_names and old_name in values and not (
            new_name == 'PAITON_CHAT_PARALLEL' and 'PAITON_PARALLEL' in present_names):
        updates[new_name] = values[old_name]
# A saved size may be an intentional override, even when it matches an old default.
updates["BOOTSTRAP_NETWORK"] = network
updates.update({'PAITON_IMAGE_PROFILE': profile, 'PAITON_REF': revision})
if values.get("COMPOSE_FILE", "") not in ("", "docker-compose.yml", "docker-compose.yml:compose.gpu.yml"):
    raise SystemExit("Review custom COMPOSE_FILE before installing Paiton.")
updates["COMPOSE_FILE"] = "docker-compose.yml:compose.gpu.yml"
updates.update({'AI_STACK_ROOT': str(root), 'PUBLIC_IP_OR_DOMAIN': host, 'PUBLIC_ALIAS_ORIGINS': alias_origins,
           'PAITON_API_KEY': key, 'GRAFANA_ADMIN_PASSWORD': password,
           'GRAFANA_SECRET_KEY': grafana_secret,
           'ROCM_GFX_TARGETS': os.environ['AI_INSTALL_GFX']})
# Migrate only the exact obsolete bundled image defaults; preserve custom values.
if values.get('IMAGE_GENERATION_MODEL') == 'flux2-dev-Q4_K_M.gguf' and values.get('IMAGE_SIZE') == '1104x1472':
    updates['IMAGE_SIZE'] = '1024x1024'
validate_paiton({**values, **updates})
updates['HF_TOKEN'] = hf_token
search_secret = values.get('SEARXNG_SECRET', '')
updates['SEARXNG_SECRET'] = (secrets.token_hex(32)
                            if not search_secret or is_placeholder(search_secret) else search_secret)
updates['TERMINALS_API_KEY'] = strong_secret('TERMINALS_API_KEY', terminal_key or secrets.token_hex(32))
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
# Retire known non-secret settings only after migrating their effective values.
# Keep credentials, unknown names and references used by custom dotenv expressions.
retired_keys = {
    'LLAMA_CPP_REF', 'LLAMA_CPP_HEALTH_START_PERIOD', 'LLAMA_CPP_SMALL_CPU_BATCH_SIZE',
    'LLAMA_CPP_SMALL_UBATCH_SIZE', 'LLAMA_CPP_SMALL_CTX_SIZE', 'LLAMA_CPP_SMALL_THREADS',
    'LLAMA_CPP_SMALL_SHM_SIZE', 'OPENWEBUI_SMALL_COMPACTION_THRESHOLD',
    'LLAMA_CPP_R9700_PATCHES', 'LLAMA_CPP_UBATCH_SIZE', 'ENABLE_EVALUATION_ARENA_MODELS',
    'LLAMA_CPP_IMAGE_SOURCE', 'LLAMA_CPP_BACKEND', 'LLAMA_CPP_MODELS_MAX',
    'LLAMA_CPP_PARALLEL', 'LLAMA_CPP_SHM_SIZE', 'LLAMA_CPP_SMALL_DEVICE',
    'LLAMA_CPP_GPU_LAYERS', 'LLAMA_CPP_BATCH_SIZE', 'LLAMA_CPP_IMAGE_CTX_SIZE',
    'LLAMA_CPP_IMAGE_THREADS', 'COMFYUI_ROCM_PYTORCH_IMAGE', 'COMFYUI_GGUF_REF',
    'COMFYUI_HTTPS_PORT', 'COMFYUI_SHM_SIZE', 'COMFYUI_HIP_VISIBLE_DEVICES',
    'COMFYUI_IDLE_UNLOAD_SECONDS', 'ENABLE_IMAGE_PROMPT_GENERATION',
    'IMAGE_GENERATION_MODEL', 'IMAGE_STEPS', 'IMAGE_EDIT_MODEL', 'WAN_VIDEO',
    'VIDEO_GENERATION_TIMEOUT', 'WAN_VAAPI_DEVICE', 'GPU_INDEX', 'VRAM_SOURCE',
    'RESERVE_VRAM_MB', 'WAN_RESERVE_VRAM_MB', 'VRAM_THRESHOLD_PCT', 'VRAM_CHECK_INTERVAL',
    'VRAM_COOLDOWN_SECONDS', 'VRAM_HYSTERESIS_MB', 'VRAM_HYSTERESIS_PCT',
    'VRAM_AGGRESSIVE_FREE', 'VRAM_AGGRESSIVE_DELAY_SECONDS', 'VRAM_HTTP_TIMEOUT',
    'VRAM_COMMAND_TIMEOUT', 'VRAM_ERROR_LOG_INTERVAL', 'VRAM_STATS_INTERVAL', 'VRAM_DEBUG',
}
for name in ('TASK_MODEL', 'TASK_MODEL_EXTERNAL', 'SYSTEM_MODEL', 'SYSTEM_MODEL_EXTERNAL',
             'CONTEXT_COMPACTION_MODEL'):
    if values.get(name) in ('Big', 'Small'):
        retired_keys.add(name)
if values.get('COMFYUI_URL') == 'http://comfyui:8188':
    retired_keys.add('COMFYUI_URL')
# Keep optional overrides and credentials. Remove obsolete switches only when
# their behavior is fixed by the offline or image API contract.
retired_keys.update({"WHISPER_MODEL_AUTO_UPDATE", "IMAGE_EDIT_SIZE"})
retired_keys.difference_update(re.findall(r'\$\{?([A-Za-z_][A-Za-z0-9_]*)', original))


def renamed_reference(match):
    name = match['name']
    if name not in renamed:
        return match[0]
    return match[0][:-len(name)] + renamed[name]


lines, seen, referenced = [], set(), set()
for line in original.splitlines():
    assignment = re.match(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=', line)
    name = assignment[1] if assignment else None
    name = renamed.get(name, name)
    if name in retired_keys:
        continue
    if name not in updates:
        # Keep the original template's setup instructions accurate after upgrade.
        if line.lstrip().startswith('#'):
            if line == '# Supply a reviewed 40-character upstream commit with --paiton-ref.':
                line = '# Resolve Paiton latest during installation and updates.'
            line = line.replace('config/llama-cpp/api-key.txt', 'secrets/paiton-api-key.txt')
            for previous, current in renamed.items():
                line = re.sub(rf'\b{previous}\b', current, line)
        # Migrate references without expanding single-quoted literals or escaped dollars.
        if assignment and not line[assignment.end():].lstrip().startswith("'"):
            rewritten = re.sub(r'\$\$|\$\{?(?P<name>[A-Za-z_][A-Za-z0-9_]*)', renamed_reference, line)
            if rewritten != line:
                referenced.add(name)
                line = rewritten
        lines.append(line)
    elif name not in seen:
        lines.append(f"{name}='{updates[name]}'")
        seen.add(name)
lines.extend(f"{k}='{v}'" for k,v in updates.items() if k not in seen)
updated = '\n'.join(lines) + '\n'
# Retain this marker across interrupted installs until consumers are recreated.
previous_key = file_key or legacy_key
if previous_key and previous_key != key:
    (root/'.installer-recreate-required').touch(mode=0o600)
    print('Model API key rotated. Update external API clients; managed WebUI connections are synchronized at startup.')
if updated != original:
    backup = path.with_name('.env.backup-' + datetime.datetime.now().strftime('%Y%m%d%H%M%S%f'))
    with path.open('rb') as current, os.fdopen(os.open(
            backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as saved:
        shutil.copyfileobj(current, saved)
    with tempfile.NamedTemporaryFile(mode="w", dir=root, prefix=".env.install-", delete=False) as staging:
        staging.write(updated)
    temporary = pathlib.Path(staging.name)
    try:
        # Validate quoting and any retained references before publishing new secrets.
        resolved = read_settings(temporary)
        if any(resolved.get(name) != value for name, value in updates.items()):
            raise SystemExit("Deployment settings changed during Compose serialization. Review dotenv quoting.")
        if any(resolved.get(name) != values[name] for name in referenced):
            raise SystemExit("A custom .env reference changed during migration. Review references to renamed settings.")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
path.chmod(0o600)
secret.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
if not secret.exists() or file_key != key:
    secret.touch(mode=0o600); secret.chmod(0o600); secret.write_text(key + '\n')
certdir.mkdir(mode=0o700, parents=True, exist_ok=True)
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
