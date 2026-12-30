#!/usr/bin/env bash
# Install the AI stack on Ubuntu amd64; optionally bootstrap the AMD GPU driver.
set -Eeuo pipefail
umask 022
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
log() { printf '\n==> %s\n' "$*"; }
trap 'printf "Installation failed (line %s). Fix the issue and run the installer again.\n" "$LINENO" >&2' ERR

SOURCE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
TARGET=/opt/ai-stack
HOST_NAME=
unset AI_INSTALL_HOST_ALIASES AI_INSTALL_TRUSTED_NETWORK
GFX=
PAITON=
PAITON_REF=
WAIT_SECONDS=
START=1
NON_INTERACTIVE=0
UPDATE_FILES=0
INSTALL_GPU_DRIVER=0
GPU_DRIVER_SERIES_OVERRIDE=
usage() {
  cat <<'EOF'
sudo bash install_ai_stack.sh --host ai.example.local [options]
  --source PATH       Complete ai-stack directory (default: script directory)
  --host HOST         DNS name or IPv4 address without protocol/port
                     Optional for an existing installation
  --host-aliases LIST  Replace saved aliases with comma-separated DNS names or IPv4 addresses
                      Pass an empty string to clear aliases; omission keeps them
  --trusted-network CIDR  Trusted client network for first WebUI signup (prompted if missing)
  --gfx TARGET        e.g. gfx1201; otherwise detected using rocminfo
  --paiton turbo|original  Qwen Image profile (fresh default: turbo)
  --paiton-ref REF    latest (default branch on each update) or a 40-character commit SHA
  --wait SECONDS      Override readiness timeout (default: at least 1800 with stock settings)
  --no-start          Configure, build and download models without starting the stack
  --update-files      Back up and replace managed application/configuration files
  --install-gpu-driver Install missing GPU driver/rocminfo on supported systems
                     Never replaces a working driver or reboots automatically
  --gpu-driver-series SERIES  Select AMD release (default: GPU_DRIVER_SERIES in helper)
                     Existing drivers must match; no automatic upgrade/downgrade
  --non-interactive   Use saved values/defaults without prompting
  --help              Show help

Target: /opt/ai-stack. Requires Ubuntu amd64, systemd, working AMD GPU access,
internet access and sufficient disk space for large ROCm images and models.
Docker and AMD Container Toolkit are installed if needed.
GPU bootstrap: Ubuntu 26.04, GA 7.0 generic kernel, allowlisted Radeon GPUs.
Exit 20: reboot and rerun. Exit 21: enroll the Secure Boot MOK and rerun.
Existing differing managed files require --update-files. Backups are retained.
Credentials, TLS files, .env and data are always preserved during file updates.
Only manifest-listed build/runtime files are copied; keep the source tree for reruns.
Big and Qwen Image weights download before startup.
EOF
}
while (($#)); do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --install-gpu-driver) INSTALL_GPU_DRIVER=1; shift ;;
    --no-start) START=0; shift ;;
    --update-files) UPDATE_FILES=1; shift ;;
    --non-interactive) NON_INTERACTIVE=1; shift ;;
    --host-aliases)
      (($# >= 2)) && [[ "$2" != --* ]] || die 'Missing value for --host-aliases.'
      export AI_INSTALL_HOST_ALIASES="$2"
      shift 2 ;;
    --source|--host|--trusted-network|--gfx|--wait|--gpu-driver-series|--paiton|--paiton-ref)
      (($# >= 2)) && [[ -n "$2" ]] || die "Missing value for $1."
      case "$1" in
        --source) SOURCE=$2 ;; --host) HOST_NAME=$2 ;; --gfx) GFX=$2 ;;
        --trusted-network) export AI_INSTALL_TRUSTED_NETWORK="$2" ;;
        --paiton) PAITON=$2 ;;
        --paiton-ref) PAITON_REF=$2 ;;
        --wait) WAIT_SECONDS=$2 ;;
        --gpu-driver-series) GPU_DRIVER_SERIES_OVERRIDE=$2 ;;
      esac
      shift 2 ;;
    *) die "Unknown option: $1" ;;
  esac
done
[[ -z "$PAITON" || "$PAITON" =~ ^(turbo|original)$ ]] || die 'Invalid --paiton profile.'
[[ -z "$PAITON_REF" || "$PAITON_REF" == latest || "$PAITON_REF" =~ ^[0-9a-f]{40}$ ]] || die 'Use --paiton-ref latest or a full lowercase commit SHA.'
[[ -z "$WAIT_SECONDS" || "$WAIT_SECONDS" =~ ^[1-9][0-9]*$ ]] || die '--wait must be positive.'
[[ -z "$GFX" || "$GFX" =~ ^gfx[0-9a-f]+$ ]] || die 'Invalid GPU target.'
[[ $EUID == 0 ]] || die 'Please run with sudo bash.'
[[ $(uname -s) == Linux && -r /etc/os-release ]] || die 'Ubuntu is required.'
# Only operating system metadata is sourced as shell code, never .env.
. /etc/os-release
[[ "$ID" == ubuntu && $(dpkg --print-architecture) == amd64 ]] || die 'Ubuntu amd64 is required.'
CODENAME=${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}
[[ "$CODENAME" =~ ^[a-z]+$ ]] || die 'Missing Ubuntu codename.'
[[ -d /run/systemd/system ]] || die 'A running systemd instance is required.'
SOURCE=$(cd -- "$SOURCE" && pwd -P)
[[ "$SOURCE" != "$TARGET" ]] || die 'Keep the complete source tree outside /opt/ai-stack and run the installer from there.'
MANIFEST="$SOURCE/scripts/deployment_files.txt"
[[ -f "$MANIFEST" ]] || die "Missing deployment manifest: $MANIFEST"
while IFS= read -r file; do
  [[ "$file" != /* && "$file" != *..* && -f "$SOURCE/$file" && ! -L "$SOURCE/$file" ]] || die "Missing deployment file: $file"
done < "$MANIFEST"
for f in scripts/compose_settings.py scripts/prepare_webui_models.py scripts/install_gpu_driver.sh scripts/verify_gpu_compute.py config/openwebui/apply_open_terminal.py scripts/check_managed_files.py scripts/configure_install.py scripts/prepare_paiton.py scripts/security_settings.py scripts/lock_images.py scripts/prepare_playwright.py scripts/verify_playwright.py scripts/check_amd_runtime.py config/openwebui/apply_qwen_images.py config/openwebui/apply_openwebui_parameters.py ai-stack.service .env.example; do
  [[ -f "$SOURCE/$f" ]] || die "Missing source file: $SOURCE/$f (see --source)."
done
if [[ "$SOURCE" != "$TARGET" && -d "$TARGET" ]] && (( ! UPDATE_FILES )); then
  python3 "$SOURCE/scripts/check_managed_files.py" "$SOURCE" "$TARGET"
fi
# Hold one lock across package setup, file updates and service recreation so
# concurrent runs cannot interleave credential writes or deployment backups.
exec 9>/run/lock/ai-stack-install.lock
flock -n 9 || die 'Another installation is already running.'
# The helper is trusted installer source; state files and .env are never sourced.
. "$SOURCE/scripts/install_gpu_driver.sh"
gpu_prepare
if [[ -z "$GFX" ]]; then
  [[ "$DETECTED" != *$'\n'* ]] || die 'Multiple GPU types detected: please specify --gfx.'
  GFX=$DETECTED
fi
printf '%s\n' "$DETECTED" | grep -Fxq "$GFX" || die 'The selected --gfx target was not detected by rocminfo.'

[[ "$GFX" == gfx1201 ]] || die 'Paiton requires an R9700 (gfx1201).'
log 'Installing base packages'
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl gnupg openssl python3 rsync acl git
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 || ! docker buildx version >/dev/null 2>&1; then
  for package in docker.io docker-compose docker-compose-v2 docker-doc docker-buildx podman-docker containerd runc; do
    if [[ $(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true) == 'install ok installed' ]]; then
      die "Package conflict: $package. Resolve the existing container installation manually first."
    fi
  done
  log 'Installing Docker Engine, Compose and Buildx from the official repository'
  install -d -m 0755 /etc/apt/keyrings
  curl -fsSL --retry 3 https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod 0644 /etc/apt/keyrings/docker.asc
  cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $CODENAME
Components: stable
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc
EOF
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker
if ! command -v amd-ctk >/dev/null; then
  log 'Installing AMD Container Toolkit'
  install -d -m 0755 /etc/apt/keyrings
  curl -fsSL --retry 3 https://repo.radeon.com/rocm/rocm.gpg.key | gpg --batch --yes --dearmor -o /etc/apt/keyrings/rocm.gpg
  chmod 0644 /etc/apt/keyrings/rocm.gpg
  printf 'deb [arch=amd64 signed-by=/etc/apt/keyrings/rocm.gpg] https://repo.radeon.com/amd-container-toolkit/apt/ %s main\n' "$CODENAME" > /etc/apt/sources.list.d/amd-container-toolkit.list
  apt-get update
  apt-get install -y amd-container-toolkit
fi
# Reconfigure the daemon only if the AMD runtime is missing; a Docker restart
# also affects unrelated containers on this host.
if ! docker info --format '{{json .Runtimes}}' | python3 "$SOURCE/scripts/check_amd_runtime.py"; then
  if [[ -f /etc/docker/daemon.json ]]; then cp -p /etc/docker/daemon.json "/etc/docker/daemon.json.ai-stack-$(date +%Y%m%d%H%M%S).bak"; fi
  amd-ctk runtime configure
  systemctl restart docker
fi
docker info --format '{{json .Runtimes}}' | python3 "$SOURCE/scripts/check_amd_runtime.py"

log 'Preparing stack files and configuration'
[[ ! -L "$TARGET" ]] || die 'The deployment root must be a real directory.'
install -d -o root -g root -m 0755 "$TARGET"
# Repair existing managed paths too. --ignore-existing skips file metadata.
# Do not follow links or recurse into service data or operator-owned files.
while IFS= read -r file; do
  path="$TARGET/$file"
  [[ "$(realpath -m "$path")" == "$path" ]] || die "Unexpected deployment symlink: $file"
  if [[ -e "$path" ]]; then
    [[ -f "$path" && "$(stat -c %h "$path")" == 1 ]] || die "Expected a regular managed file: $file"
  fi
  while [[ "$path" != "$TARGET" ]]; do
    if [[ -e "$path" ]]; then
      chown root:root "$path"
      chmod go-w "$path"
    fi
    path=$(dirname "$path")
  done
done < "$MANIFEST"
# Protect installer-written credentials before validating or updating them.
for file in .env secrets/paiton-api-key.txt config/llama-cpp/api-key.txt config/nginx/certs; do
  [[ "$(realpath -m "$TARGET/$file")" == "$TARGET/$file" ]] || die "Unexpected credential path: $file"
  if [[ "$file" != config/nginx/certs && -e "$TARGET/$file" ]]; then
    [[ -f "$TARGET/$file" && "$(stat -c %h "$TARGET/$file")" == 1 ]] || die "Expected a regular credential file: $file"
    chown root:root "$TARGET/$file"
    # Preserve the Prometheus read ACL even if subsequent validation fails.
    if [[ "$file" == .env ]]; then chmod 0600 "$TARGET/$file"; fi
  fi
done
install -d -o root -g root -m 0700 "$TARGET/secrets"
install -d -o root -g root -m 0700 "$TARGET/config/nginx/certs"
# Validate the requested revision and saved settings before archiving runtime files.
if [[ ! -f "$TARGET/.env" ]]; then
  template="$SOURCE/.env.example"
  if [[ -f "$SOURCE/.env" ]]; then template="$SOURCE/.env"; fi
  install -m 0600 "$template" "$TARGET/.env"
fi
export AI_INSTALL_PAITON="$PAITON" AI_INSTALL_PAITON_REF="$PAITON_REF"
export AI_INSTALL_SOURCE="$SOURCE"
export AI_INSTALL_NON_INTERACTIVE="$NON_INTERACTIVE"
export AI_INSTALL_HOST="$HOST_NAME" AI_INSTALL_GFX="$GFX"
python3 "$SOURCE/scripts/configure_install.py"

if [[ "$SOURCE" != "$TARGET" ]]; then
  # Only explicitly listed build/runtime files enter the deployment directory.
  # Setup helpers, documentation and source credentials are not in the manifest.
  if ((UPDATE_FILES)); then
    backup="$TARGET/.installer-backups/$(date +%Y%m%d%H%M%S)-$$"
    install -d -m 0700 "$backup"
    rsync -ar --chown=root:root --chmod=D755,F644 --checksum --backup --backup-dir="$backup" --files-from="$MANIFEST" "$SOURCE/" "$TARGET/"
    # Archive replaced managed files so providers no longer load them.
    for retired in \
      compose.install.yml \
      llama_cpp_cpu.dockerfile \
      config/llama-cpp-small/models.ini \
      compose.llama-images.yml \
      llama_cpp_rocm.dockerfile \
      comfyui_rocm.dockerfile \
      config/llama-cpp/api-key.txt \
      config/llama-cpp/models.ini \
      config/llama-metrics-discovery/llama_metrics_discovery.py \
      config/nginx/openwebui-timeout.conf.template \
      config/grafana/provisioning/dashboards/files/llamacpp-monitoring.json \
      config/openwebui/verify_qwen_workflows.py \
      config/openwebui/qwen-image-2.1_image.json \
      config/openwebui/qwen-image-2.1_nodes.json \
      config/openwebui/qwen-image-2.1-edit_image.json \
      config/openwebui/qwen-image-2.1-edit_nodes.json \
      config/comfyui/workflows/unsloth_qwen_image_2_1.json \
      config/comfyui/workflows/unsloth_qwen_image_2_1_edit.json \
      config/openwebui/wan_video.py \
      config/openwebui/wan22_text_to_video.json \
      config/openwebui/wan22_image_to_video.json \
      config/comfyui/workflows/wan22_text_to_video.json \
      config/comfyui/workflows/wan22_image_to_video.json \
      config/comfyui/unsloth_qwen_image.py \
      config/comfyui/unsloth_wan/__init__.py \
      config/comfyui/unsloth_wan/checkpoint.py \
      config/comfyui/unsloth_wan/runtime.py \
      config/comfyui/unsloth_wan/vaapi.py \
      config/comfyui/paiton_image.py \
      config/openwebui/paiton-qwen_image.json \
      config/openwebui/paiton-qwen_nodes.json \
      config/openwebui/paiton-qwen-edit_image.json \
      config/openwebui/paiton-qwen-edit_nodes.json \
      config/paiton/dashboard.json \
      config/openwebui/qwen-image-2512_image.json \
      config/openwebui/qwen-image-2512_nodes.json \
      config/openwebui/qwen-image-edit-2511_image.json \
      config/openwebui/qwen-image-edit-2511_nodes.json \
      config/comfyui/workflows/unsloth_qwen_image_2512.json \
      config/comfyui/workflows/unsloth_qwen_image_edit_2511.json \
      config/grafana/provisioning/dashboards/files/llama-cpp-inference-stack.json; do
      if [[ -f "$TARGET/$retired" ]]; then
        install -d -m 0700 "$backup/$(dirname "$retired")"
        mv "$TARGET/$retired" "$backup/$retired"
      fi
    done
  else
    rsync -ar --chown=root:root --chmod=D755,F644 --ignore-existing --files-from="$MANIFEST" "$SOURCE/" "$TARGET/"
  fi
fi
# Keep non-root services able to read the manifest even with a restrictive source umask.
while IFS= read -r file; do
  chown root:root "$TARGET/$file"
  chmod 0644 "$TARGET/$file"
done < "$MANIFEST"
chmod 0755 "$TARGET/config/nginx/15-alias-origins.sh"
# Bind-mounted configuration may have changed without changing Compose.
# Retain this marker through --no-start or failed installation attempts.
touch "$TARGET/.installer-recreate-required"
cd "$TARGET"
# Compose parses .env directly. Values are never converted into shell code.
# The parent environment must not override the saved configuration.
AI_USE_IMAGE_LOCK=0
compose() {
  local image_lock_args=()
  local browser_build_args=()
  if [[ -f "$TARGET/compose.playwright.json" ]]; then browser_build_args=(-f "$TARGET/compose.playwright.json"); fi
  if ((AI_USE_IMAGE_LOCK)); then image_lock_args=(-f "$TARGET/compose.image-lock.json"); fi
  env -i PATH="$PATH" HOME=/root docker compose --project-name ai-stack --env-file "$TARGET/.env" -f "$TARGET/docker-compose.yml" -f "$TARGET/compose.gpu.yml" "${browser_build_args[@]}" "${image_lock_args[@]}" "$@"
}
log 'Resolving Paiton images and offline model caches'
python3 "$SOURCE/scripts/prepare_paiton.py" --root "$TARGET"

install -d -m 0750 data/{grafana,prometheus,openwebui,terminals,searxng,search-gateway}
chown 65534:65534 data/search-gateway
# Match the upstream Grafana and Prometheus container UIDs for writable data.
chown -R 472:0 data/grafana
chown -R 65534:65534 data/prometheus
chown root:root .env secrets/paiton-api-key.txt config/nginx/certs/nginx.key
chmod 0600 .env secrets/paiton-api-key.txt config/nginx/certs/nginx.key
# Prometheus runs as UID 65534 and must read the same bind-mounted secret.
setfacl -m u:65534:r secrets/paiton-api-key.txt
compose config --quiet

log 'Building Open WebUI with the pinned Pandoc binary wheel and checking document conversion'
compose build openwebui
log 'Preparing and verifying the persistent WebUI model cache'
webui_image=$(compose config --format json openwebui | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["openwebui"]["image"])')
whisper_model=$(compose config --format json openwebui | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["openwebui"]["environment"]["WHISPER_MODEL"])')
# Mount only cache files. The preparation process needs no application secrets or DB.
for phase in prepare verify; do
  cache_args=()
  if [[ "$phase" == verify ]]; then
    cache_args=(--network none -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1)
  fi
  docker run --rm -i --pull never "${cache_args[@]}" --entrypoint python \
    -e "WHISPER_MODEL=$whisper_model" -e WHISPER_MODEL_DIR=/app/backend/data/cache/whisper/models \
    -v "$TARGET/data/openwebui/cache:/app/backend/data/cache" \
    "$webui_image" - "$phase" < "$SOURCE/scripts/prepare_webui_models.py"
done
log 'Deriving the remote browser version from the built Open WebUI image'
python3 "$SOURCE/scripts/prepare_playwright.py" --root "$TARGET"
compose build playwright
compose pull web-egress nginx terminals searxng search-gateway paiton paiton-images prometheus grafana
# SearXNG must not recursively change ownership of the managed configuration.
searxng_image=$(compose config --format json searxng | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["searxng"]["image"])')
searxng_uid=$(docker run --rm --pull never --network none --entrypoint id "$searxng_image" -u searxng)
searxng_gid=$(docker run --rm --pull never --network none --entrypoint id "$searxng_image" -g searxng)
[[ "$searxng_uid:$searxng_gid" =~ ^[1-9][0-9]*:[1-9][0-9]*$ ]] || die 'Invalid SearXNG runtime user.'
chown -R "$searxng_uid:$searxng_gid" data/searxng
# The worker is launched by Terminals, so Compose only pulls its orchestrator.
log 'Pre-pulling the configured Open Terminal workspace image'
if ! terminal_worker_image=$(compose config --format json | python3 -c '
import json
import sys

image = json.load(sys.stdin)["services"]["terminals"]["environment"]["TERMINALS_IMAGE"]
if not isinstance(image, str) or not image.strip():
    sys.exit("The terminals service must define TERMINALS_IMAGE.")
print(image)
'); then
  die 'Could not resolve the Open Terminal workspace image from Compose.'
fi
docker image pull -- "$terminal_worker_image"
log 'Checking browser compatibility, sandbox and egress in a disposable project'
# This also runs with --no-start: only disposable check containers are started.
python3 "$SOURCE/scripts/verify_playwright.py" --root "$TARGET"
log 'Checking GPU computation in both Paiton images'
for worker in paiton-chat paiton-image; do
  compose run --rm --no-deps --pull never -T --entrypoint python3 "$worker" - < "$SOURCE/scripts/verify_gpu_compute.py"
done
# Publish the new boot images only after the selected backend passes its check.
python3 "$SOURCE/scripts/lock_images.py" --root "$TARGET"
AI_USE_IMAGE_LOCK=1

if ((START)); then
  log 'Starting the stack and checking readiness'
  if [[ -z "$WAIT_SECONDS" ]]; then
    # Allow a second cold launch if the sleep-enabled entrypoint fails.
    WAIT_SECONDS=$(compose config --format json paiton-chat | python3 -c '
import json, sys
worker = json.load(sys.stdin)["services"]["paiton-chat"]
start = int(worker["environment"]["PAITON_START_SECONDS"])
print(max(1800, 2 * start + 300))
')
  fi
  recreate_args=()
  if [[ -e .installer-recreate-required ]]; then recreate_args=(--force-recreate); fi
  # Retire the destructive legacy reset before activating the new deployment.
  if systemctl list-unit-files ai-stack-terminal-reset.timer --no-legend | grep -q ai-stack-terminal-reset; then
    systemctl disable --now ai-stack-terminal-reset.timer
    systemctl stop ai-stack-terminal-reset.service
    rm -f /etc/systemd/system/ai-stack-terminal-reset.{timer,service}
  fi
  # Scope legacy cleanup to containers owned by this Compose project.
  for worker in open-terminal llama-cpp llama-cpp-small comfyui llama-metrics-discovery; do
    ids=$(docker ps -aq --filter label=com.docker.compose.project=ai-stack --filter "label=com.docker.compose.service=$worker")
    while read -r id; do
      if [[ -n "$id" ]]; then docker stop "$id"; docker rm "$id"; fi
    done <<< "$ids"
  done
  if ! compose up -d --no-build --wait --wait-timeout "$WAIT_SECONDS" "${recreate_args[@]}"; then
    compose ps -a
    die "Services are not ready. In $TARGET, check logs with docker compose -f docker-compose.yml -f compose.gpu.yml logs."
  fi
  compose exec -T nginx nginx -t
  for proxy in paiton paiton-images; do compose exec -T "$proxy" nginx -t; done
  origin=$(compose config --format json nginx | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["nginx"]["environment"]["PUBLIC_ORIGIN"])')
  curl --noproxy '*' --connect-to '::127.0.0.1:8443' -kfsS --retry 10 --retry-delay 3 --retry-all-errors --max-time 15 "$origin/health" >/dev/null
  # Verify reachability from the only image client, without starting Qwen.
  compose exec -T openwebui python - <<'PY_CHECK'
import json, os, urllib.request
with urllib.request.urlopen(os.environ["IMAGES_OPENAI_API_BASE_URL"] + "/models", timeout=10) as response:
    if [m["id"] for m in json.load(response)["data"]] != [os.environ["IMAGE_GENERATION_MODEL"]]:
        raise SystemExit("Paiton image profile mismatch")
PY_CHECK
  compose exec -T openwebui python /etc/openwebui/apply_qwen_images.py
  compose exec -T openwebui python /etc/openwebui/apply_open_terminal.py
  compose exec -T openwebui python /etc/openwebui/apply_openwebui_parameters.py --browser-loader-only
  # Database-backed settings are cached in the web process; restart after writes.
  compose restart openwebui
  compose up -d --no-build --wait --wait-timeout "$WAIT_SECONDS" openwebui
  # Check that Prometheus actually parsed the configured rules.
  compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
  rm -f .installer-recreate-required
  log 'Configuring systemd autostart'
  if [[ -f /etc/systemd/system/ai-stack.service ]]; then
    cp -p /etc/systemd/system/ai-stack.service "/etc/systemd/system/ai-stack.service.backup-$(date +%Y%m%d%H%M%S)"
  fi
  install -m 0644 "$SOURCE/ai-stack.service" /etc/systemd/system/ai-stack.service
  systemctl daemon-reload
  systemctl enable --now ai-stack.service
  compose ps
fi
log 'Setup complete'
printf 'Configuration and credentials: %s/.env (readable by root only)\n' "$TARGET"
compose config --format json | python3 -c '
import json, sys

services = json.load(sys.stdin)["services"]
origins = services["nginx"]["environment"]
public = origins["PUBLIC_ORIGIN"]
print(f"Open WebUI: {public}/")
print(f"Grafana: {public}/grafana/ (admin)")
group = services["openwebui"]["environment"]["OPEN_TERMINAL_ACCESS_GROUP"].strip()
print(f"Terminal access: add trusted users to the {group} group in Open WebUI.")
'
printf 'Self-signed TLS: expect a browser warning. Big loads at startup. Qwen Image loads only on demand.\n'
