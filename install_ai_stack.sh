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
unset AI_INSTALL_HOST_ALIASES
GFX=
LLAMA_REF=
LLAMA_BACKEND=
LLAMA_IMAGE=
SMALL_DEVICE=
PAITON=
PAITON_REF=
WAN_VIDEO=
WAIT_SECONDS=1800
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
  --gfx TARGET        e.g. gfx1201; otherwise detected using rocminfo
  --llama-image local|rdna-boosts  Build locally (default) or pull the RDNA Boosts ROCm GPU image
  --llama-ref REF     Upstream llama.cpp revision for local builds (saved value or master)
  --llama-backend rocm|vulkan  GPU backend for llama.cpp (default: rocm; ComfyUI uses ROCm)
  --paiton off|chat|turbo|original  Optional R9700 profile (forces Small to CPU)
  --paiton-ref SHA    Reviewed upstream Git commit (40 lowercase hex digits)
  --wan-video on|off  Install local Wan video generation (fresh default: off; 15.70 GB)
  --small-device cpu|gpu  Select Small model device explicitly (also unattended)
  --wait SECONDS      Service readiness timeout (default: 1800)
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
Chat models, Qwen image assets and selected Wan video weights download before startup.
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
    --source|--host|--gfx|--llama-ref|--llama-backend|--llama-image|--wait|--gpu-driver-series|--small-device|--wan-video|--paiton|--paiton-ref)
      (($# >= 2)) && [[ -n "$2" ]] || die "Missing value for $1."
      case "$1" in
        --source) SOURCE=$2 ;; --host) HOST_NAME=$2 ;; --gfx) GFX=$2 ;;
        --small-device) SMALL_DEVICE=$2 ;;
        --paiton) PAITON=$2 ;;
        --paiton-ref) PAITON_REF=$2 ;;
        --wan-video) WAN_VIDEO=$2 ;;
        --llama-backend) LLAMA_BACKEND=$2 ;;
        --llama-image) LLAMA_IMAGE=$2 ;;
        --llama-ref) LLAMA_REF=$2 ;; --wait) WAIT_SECONDS=$2 ;;
        --gpu-driver-series) GPU_DRIVER_SERIES_OVERRIDE=$2 ;;
      esac
      shift 2 ;;
    *) die "Unknown option: $1" ;;
  esac
done
[[ -z "$PAITON" || "$PAITON" =~ ^(off|chat|turbo|original)$ ]] || die 'Invalid --paiton profile.'
[[ -z "$PAITON_REF" || "$PAITON_REF" =~ ^[0-9a-f]{40}$ ]] || die 'Invalid --paiton-ref SHA.'
[[ "$WAIT_SECONDS" =~ ^[1-9][0-9]*$ ]] || die '--wait must be positive.'
[[ -z "$GFX" || "$GFX" =~ ^gfx[0-9a-f]+$ ]] || die 'Invalid GPU target.'
[[ -z "$LLAMA_REF" || "$LLAMA_REF" =~ ^[a-zA-Z0-9][a-zA-Z0-9._/-]*$ ]] || die 'Invalid llama.cpp reference.'
[[ -z "$SMALL_DEVICE" || "$SMALL_DEVICE" == cpu || "$SMALL_DEVICE" == gpu ]] || die '--small-device must be cpu or gpu.'
[[ -z "$LLAMA_BACKEND" || "$LLAMA_BACKEND" == rocm || "$LLAMA_BACKEND" == vulkan ]] || die '--llama-backend must be rocm or vulkan.'
[[ -z "$LLAMA_IMAGE" || "$LLAMA_IMAGE" == local || "$LLAMA_IMAGE" == rdna-boosts ]] || die '--llama-image must be local or rdna-boosts.'
[[ "$LLAMA_IMAGE" != rdna-boosts || "$LLAMA_BACKEND" != vulkan ]] || die 'RDNA Boosts uses ROCm. Choose --llama-image local for Vulkan.'
[[ -z "$WAN_VIDEO" || "$WAN_VIDEO" == on || "$WAN_VIDEO" == off ]] || die '--wan-video must be on or off.'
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
  [[ -f "$SOURCE/$file" ]] || die "Missing deployment file: $file"
done < "$MANIFEST"
for f in scripts/install_gpu_driver.sh scripts/verify_gpu_compute.py config/openwebui/apply_open_terminal.py scripts/download_models.py scripts/check_managed_files.py scripts/configure_install.py scripts/prepare_paiton.py scripts/security_settings.py scripts/lock_images.py scripts/prepare_playwright.py scripts/verify_playwright.py scripts/check_amd_runtime.py scripts/verify_comfyui_gpu.py config/openwebui/apply_qwen_images.py config/openwebui/apply_openwebui_parameters.py config/openwebui/verify_qwen_workflows.py ai-stack.service .env.example; do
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

log 'Installing base packages'
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl gnupg openssl python3 rsync acl apache2-utils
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
install -d -m 0755 "$TARGET"
if [[ "$SOURCE" != "$TARGET" ]]; then
  # Only explicitly listed build/runtime files enter the deployment directory.
  # Setup helpers, documentation and source credentials are not in the manifest.
  if ((UPDATE_FILES)); then
    backup="$TARGET/.installer-backups/$(date +%Y%m%d%H%M%S)-$$"
    install -d -m 0700 "$backup"
    rsync -ar --checksum --backup --backup-dir="$backup" --files-from="$MANIFEST" "$SOURCE/" "$TARGET/"
    # Archive replaced managed files so providers no longer load them.
    for retired in \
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
    rsync -ar --ignore-existing --files-from="$MANIFEST" "$SOURCE/" "$TARGET/"
  fi
  if [[ ! -f "$TARGET/.env" && -f "$SOURCE/.env" ]]; then
    install -m 0600 "$SOURCE/.env" "$TARGET/.env"
  fi
fi
# Bind-mounted configuration may have changed without changing Compose.
# Retain this marker through --no-start or failed installation attempts.
touch "$TARGET/.installer-recreate-required"
cd "$TARGET"
if [[ ! -f .env ]]; then install -m 0600 "$SOURCE/.env.example" .env; fi
# Compose parses .env directly. Values are never converted into shell code.
# The parent environment must not override the saved configuration.
AI_USE_IMAGE_LOCK=0
compose() {
  local image_lock_args=()
  local browser_build_args=()
  if [[ -f "$TARGET/compose.playwright.json" ]]; then browser_build_args=(-f "$TARGET/compose.playwright.json"); fi
  if ((AI_USE_IMAGE_LOCK)); then image_lock_args=(-f "$TARGET/compose.image-lock.json"); fi
  env -i PATH="$PATH" HOME=/root docker compose --project-name ai-stack --env-file "$TARGET/.env" -f "$TARGET/docker-compose.yml" -f "$TARGET/compose.gpu.yml" -f "$TARGET/compose.install.yml" "${browser_build_args[@]}" "${image_lock_args[@]}" "$@"
}
export AI_INSTALL_PAITON="$PAITON" AI_INSTALL_PAITON_REF="$PAITON_REF"
export AI_INSTALL_SOURCE="$SOURCE"
export AI_INSTALL_NON_INTERACTIVE="$NON_INTERACTIVE"
export AI_INSTALL_WAN_VIDEO="$WAN_VIDEO"
export AI_INSTALL_SMALL_DEVICE="$SMALL_DEVICE"
export AI_INSTALL_LLAMA_BACKEND="$LLAMA_BACKEND"
export AI_INSTALL_LLAMA_IMAGE="$LLAMA_IMAGE"
export AI_INSTALL_HOST="$HOST_NAME" AI_INSTALL_GFX="$GFX" AI_INSTALL_REF="$LLAMA_REF"
python3 "$SOURCE/scripts/configure_install.py"

# Only the explicit Paiton profile checks out and executes the reviewed upstream launcher.
if ! command -v git >/dev/null; then
  profile=$(env -i PATH="$PATH" HOME=/root docker compose --env-file "$TARGET/.env" -f "$TARGET/docker-compose.yml" config --environment | grep '^PAITON_PROFILE=')
  if [[ "$profile" != PAITON_PROFILE=off ]]; then apt-get install -y git; fi
fi
python3 "$SOURCE/scripts/prepare_paiton.py" --root "$TARGET"

# Resolve moving source refs before Docker evaluates its build cache.
python3 "$SOURCE/scripts/lock_images.py" --root "$TARGET" --prepare-builds
install -d -m 0750 data/{grafana,prometheus,openwebui,terminals,llama-cpp,comfyui,searxng,search-gateway}
chown 65534:65534 data/search-gateway
install -d -m 0750 data/comfyui/{input,output,user,models,custom_nodes}
install -d -m 0750 data/comfyui/models/{checkpoints,vae,loras,unet,text_encoders}
# Match the upstream Grafana and Prometheus container UIDs for writable data.
chown -R 472:0 data/grafana
chown -R 65534:65534 data/prometheus
chown root:root .env config/llama-cpp/api-key.txt config/nginx/certs/nginx.key
chmod 0600 .env config/llama-cpp/api-key.txt config/nginx/certs/nginx.key
# Prometheus runs as UID 65534 and must read the same bind-mounted secret.
setfacl -m u:65534:r config/llama-cpp/api-key.txt
find config/grafana -type d -exec chmod 0755 {} +
find config/grafana -type f -exec chmod 0644 {} +
compose config --quiet

# Read the effective target after the configuration helper has applied any interactive choice.
services=$(compose config --services)
if grep -Fxq paiton-chat <<< "$services"; then
  llama_target=paiton
else
  llama_target=$(compose config --format json llama-cpp | python3 -c 'import json, sys; print(json.load(sys.stdin)["services"]["llama-cpp"].get("build", {}).get("target", "rdna-boosts"))')
fi
case "$llama_target" in
  paiton) ;;
  gpu-rocm|rdna-boosts) device_pattern='(ROCm|HIP)' ;;
  gpu-vulkan) device_pattern='Vulkan' ;;
  *) die "Unsupported llama.cpp build target: $llama_target" ;;
esac
log "Preparing inference images for $GFX (llama.cpp GPU profile: $llama_target)"
if [[ "$llama_target" == paiton ]]; then
  compose pull --policy always llama-cpp
  compose build comfyui llama-cpp-small
elif [[ "$llama_target" == rdna-boosts ]]; then
  log 'Pulling the RDNA Boosts GPU image'
  compose pull --ignore-buildable --policy always llama-cpp llama-cpp-small
  # Only CPU-mode Small has a build definition with this image source.
  compose build comfyui llama-cpp-small
else
  compose build llama-cpp comfyui
  compose build llama-cpp-small
fi
log 'Building Open WebUI with the pinned Pandoc binary wheel and checking document conversion'
compose build openwebui
log 'Deriving the remote browser version from the built Open WebUI image'
python3 "$SOURCE/scripts/prepare_playwright.py" --root "$TARGET"
compose build playwright
compose pull web-egress nginx terminals searxng search-gateway llama-metrics-discovery prometheus grafana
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
log 'Checking GPU computation in the ComfyUI ROCm container'
compose run --rm --no-deps --pull never -T --entrypoint python3 comfyui - < "$SOURCE/scripts/verify_gpu_compute.py"
if [[ "$llama_target" == paiton ]]; then
  for worker in paiton-chat paiton-image; do
    if grep -Fxq "$worker" <<< "$services"; then
      compose run --rm --no-deps --pull never -T --entrypoint python3 "$worker" - < "$SOURCE/scripts/verify_gpu_compute.py"
    fi
  done
else
  log 'Checking GPU visibility in the selected llama.cpp runtime'
  if ! LLAMA_DEVICES=$(compose run --rm --no-deps --pull never -T llama-cpp --list-devices 2>&1); then
    printf '%s\n' "$LLAMA_DEVICES" >&2
    die 'The llama.cpp GPU runtime check failed.'
  fi
  printf '%s\n' "$LLAMA_DEVICES"
  grep -Eq "^[[:space:]]*${device_pattern}[0-9]+:" <<< "$LLAMA_DEVICES" || die "llama.cpp did not list a GPU for $llama_target."
fi
# Publish the new boot images only after the selected backend passes its check.
python3 "$SOURCE/scripts/lock_images.py" --root "$TARGET"
AI_USE_IMAGE_LOCK=1

# Prefetch is intentionally before service startup: readiness should not wait on
# multi-gigabyte model downloads. This step still runs with --no-start.
log 'Downloading configured chat, image and optional video models'
python3 "$SOURCE/scripts/download_models.py" --root "$TARGET"

if ((START)); then
  log 'Starting the stack and checking readiness'
  recreate_args=()
  if [[ -e .installer-recreate-required ]]; then recreate_args=(--force-recreate); fi
  # Retire the destructive legacy reset before activating the new deployment.
  if systemctl list-unit-files ai-stack-terminal-reset.timer --no-legend | grep -q ai-stack-terminal-reset; then
    systemctl disable --now ai-stack-terminal-reset.timer
    systemctl stop ai-stack-terminal-reset.service
    rm -f /etc/systemd/system/ai-stack-terminal-reset.{timer,service}
  fi
  # Remove only the legacy shared container; preserve its bind-mounted files.
  if docker container inspect open-terminal >/dev/null 2>&1; then
    docker stop open-terminal
    docker rm open-terminal
  fi
  # Retire only former managed workers. Leaving Big alive would strand its VRAM on rollback.
  for worker in paiton-chat paiton-image; do
    if ! grep -Fxq "$worker" <<< "$services"; then
      ids=$(docker ps -aq --filter label=com.docker.compose.project=ai-stack --filter "label=com.docker.compose.service=$worker" --filter label=ai-stack.paiton.image)
      while read -r id; do
        if [[ -n "$id" ]]; then docker stop "$id"; docker rm "$id"; fi
      done <<< "$ids"
    fi
  done
  if ! compose up -d --no-build --wait --wait-timeout "$WAIT_SECONDS" "${recreate_args[@]}"; then
    compose ps -a
    die "Services are not ready. In $TARGET, check logs with docker compose -f docker-compose.yml -f compose.gpu.yml -f compose.install.yml logs."
  fi
  # Compose waited for the ComfyUI HTTP health check. Verify its GPU separately.
  compose exec -T comfyui python3 - < "$SOURCE/scripts/verify_comfyui_gpu.py"
  curl -kfsS --retry 10 --retry-delay 3 --retry-all-errors --max-time 15 https://localhost:8443/health >/dev/null
  compose exec -T openwebui python /etc/openwebui/verify_qwen_workflows.py
  compose exec -T openwebui python /etc/openwebui/wan_video.py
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
compose config --format json nginx | python3 -c '
import json, sys

origins = json.load(sys.stdin)["services"]["nginx"]["environment"]
public, comfy = origins["PUBLIC_ORIGIN"], origins["COMFYUI_ORIGIN"]
print(f"Open WebUI: {public}/")
print(f"Grafana: {public}/grafana/ (admin)")
print(f"ComfyUI: {comfy}/ (HTTPS Basic auth; credentials in .env)")
'
printf 'Terminal access: add trusted users to the Terminal-Zugriff group in Open WebUI.\n'
printf 'Self-signed TLS: expect a browser warning. The routers load their configured startup models from the local cache.\n'
