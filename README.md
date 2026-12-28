# AMD GPU Passthrough on Proxmox with Ubuntu VM and AI Stack

> This guide covers AMD GPU passthrough on Proxmox VE for an Ubuntu virtual
> machine and deployment of the Docker-based AI stack in this repository.
> Ollama is optional and is only used as a separate GPU smoke test.

The stack includes llama.cpp, Open WebUI, Open Terminal, ComfyUI, SearXNG web search, and observability services.
ComfyUI is configured to build from
`rocm/pytorch:rocm10.2.0_ubuntu26.04_py3.14_pytorch_release_2.15.0`, with
the latest stable ComfyUI release and bundled ComfyUI-GGUF nodes.

---

# Overview

For a file-by-file explanation of runtime settings, workflow JSON, and update
behavior, see [CONFIGURATION.md](CONFIGURATION.md).

For the experimental single-R9700 option, see [Paiton installation and rollback](INSTALL.md#optional-paiton-on-one-r9700).
It retains the Big API, moves Small to CPU and coordinates chat with Open WebUI
image generation, editing and Wan. The remaining examples use the default llama.cpp profile.

## Prerequisites

- Proxmox VE host
- AMD GPU
- Ubuntu VM (UEFI)
- Hardware virtualization enabled in BIOS
- Root access to both Proxmox and Ubuntu

---

# Hardware Preparation (BIOS)

Before configuring Proxmox, enable the required virtualization and PCIe features in your BIOS.

## Enable the Following Settings

- **IOMMU (Intel VT-d or AMD-Vi)**
- **Above 4G Memory Mapping**
- **Resizable BAR**
- **IOMMU Protection**

> Option names may vary depending on the motherboard manufacturer.

---

# Prepare the Proxmox Host

## Update GRUB Configuration

Edit:

```bash
/etc/default/grub
```

### For Intel Systems

```bash
GRUB_CMDLINE_LINUX_DEFAULT="quiet intel_iommu=on iommu=pt"
```

### For AMD Systems

```bash
GRUB_CMDLINE_LINUX_DEFAULT="quiet amd_iommu=on iommu=pt"
```

---

## Load VFIO Modules

Create:

```bash
/etc/modules-load.d/vfio.conf
```

Add:

```text
vfio
vfio_pci
vfio_iommu_type1
vfio_virqfd
```

---

## Blacklist the AMD Driver on the Host

Edit or create:

```bash
/etc/modprobe.d/blacklist.conf
```

Add:

```text
blacklist amdgpu
```

---

## Identify GPU Hardware IDs

Run:

```bash
lspci -nn | grep -iE "VGA|Audio"
```

Example output:

```text
03:00.0 VGA compatible controller [0300]:
Advanced Micro Devices, Inc. [AMD/ATI]
Navi 48 [Radeon AI PRO R9700] [1002:7551]

03:00.1 Audio device [0403]:
Advancedevices, Inc. [AMD/ATI]
Navi 48 HDMI/DP Audio Controller [1002:ab40]
```

### Record the Following Information

#### Hardware IDs

```text
1002:7551
1002:ab40
```

#### PCI Bus Address

```text
03:00.0
```

---

## Configure VFIO

Create:

```bash
/etc/modprobe.d/vfio.conf
```

Add:

```bash
options vfio-pci ids=1002:7551,1002:ab40 disable_vga=1
```

> Replace the IDs with those of your GPU.

---

## Apply Changes

```bash
update-grub
update-initramfs -u -k all
reboot
```

After the reboot, verify that every function passed to the VM is bound to
`vfio-pci` on the Proxmox host:

```bash
lspci -nnk -s 03:00.0
lspci -nnk -s 03:00.1
```

The output should contain `Kernel driver in use: vfio-pci`. If other devices
are in the same IOMMU group, pass through all devices in that group or move the
GPU to a different PCIe slot. Do not bypass IOMMU isolation without first
understanding the security implications.

---

# Create the Ubuntu Virtual Machine

## VM Configuration

When creating the VM, use:

### Machine Type

```text
q35
```

### CPU Type

```text
host
```

Create the VM but **do not start it yet**.

---

## Add the PCI Device

Navigate to:

**Hardware → Add → PCI Device**

Configure:

- Select the raw PCI device
- Choose the GPU PCI address (e.g. `03:00.0`)
- Enable **All Functions**
- Open **Advanced**
- Enable **ROM-Bar**
- Enable **PCI-Express**

---

# Install Ubuntu

Install Ubuntu as usual.

---

# Install QEMU Guest Agent

```bash
sudo apt update
sudo apt install qemu-guest-agent
```

Enable and start the service:

```bash
sudo systemctl enable --now qemu-guest-agent
```

---

# Install Packages

```bash
sudo apt install libssl-dev cmake curl ca-certificates gnupg openssl git wget rsync python3 acl
```

---

# Transfer SSH Keys

Copy your existing SSH keys to the VM.

Example:

```bash
ssh-copy-id user@vm-ip
```

---

# Install AMD Drivers and ROCm

The automated installer can prepare the host GPU driver on Ubuntu 26.04 with
the GA 7.0 generic kernel and supported Radeon PCI IDs. Run it inside the Ubuntu
VM after configuring GPU passthrough:

```bash
sudo bash /path/to/ai-stack/install_ai_stack.sh --host 192.168.1.50 --install-gpu-driver
```

It installs the selected AMD driver release (default 31.60) from the signed AMD repository, matching kernel
headers/DKMS and the host `rocminfo` diagnostic package. Application ROCm libraries
remain in the Docker images. Select another supported release with `--gpu-driver-series 31.70`
or change `GPU_DRIVER_SERIES` in `scripts/install_gpu_driver.sh`. A working driver
is reused only if its package can be verified against the selected release.
A mismatch stops installation; it does not trigger an automatic upgrade or downgrade.
See [driver release selection](INSTALL.md#selecting-the-driver-release) for migration.
Without the flag, an
interactive installer asks before installing missing GPU packages.

After driver installation, exit status **20** means: reboot and rerun the same
command. With Secure Boot, enroll the MOK in the Proxmox VM console during boot.
Unattended runs with an unenrolled key return **21** and explain the required
manual enrollment. The installer never initiates a reboot itself.

For the exact GPU allowlist, prerequisites, restart behavior and limitations, see
[optional host GPU installation](INSTALL.md#optional-host-gpu-driver-installation).
Other host configurations require manual preparation following AMD's
[driver installation guide](https://instinct.docs.amd.com/projects/amdgpu-docs/en/docs-31.60.0/install/detailed-install/package-manager/package-manager-ubuntu.html)
and [compatibility matrix](https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html).
For manual non-root host GPU access, add the intended user to `render` and `video`
and log in again. The installer itself runs as root.

## Optional Radeon AI PRO R9700 tuning

Run this standalone script from the source checkout inside the Ubuntu VM with
AMDGPU OverDrive already enabled. It leaves kernel parameters unchanged. Check
the board model and PCI address with `lspci -Dnn` first. The profile targets all
`amdgpu` devices with ID `1002:7551`. If none match, the script retains the
previous voltage-only behavior for a single eligible AMD GPU.

```bash
sudo bash install-gpu-undervolt.sh
journalctl -u gpu-undervolt.service -b --no-pager
```

The R9700 profile leaves the **memory clock unchanged** by default and applies
a **−75 mV core voltage offset** and a **300 W board power cap**. The script
leaves the driver in charge of the fan and does not lock memory or core DPM
states. It rejects caps above 300 W or above the card's default, even if
`power1_cap_max` reports a higher limit. Check stability under your workload
before relying on the profile. A successful driver write does not prove stability.

The script applies settings immediately and enables `gpu-undervolt.service` at
boot. It saves the selected PCI addresses, device ID and settings in
`/etc/gpu-undervolt.conf`. Each installer run starts from the defaults and
replaces the saved selection and settings. For example, to tune one card with
a lower power cap and a smaller voltage reduction, run

```bash
sudo bash install-gpu-undervolt.sh --gpus 0000:03:00.0 --tdp 220 --undervolt-offset -50
```

Use `--memory-clock 1350` only if you want to set the maximum memory controller
clock to 1350 MHz now and at boot. This can overclock the memory. To remove a
saved override, including the previous 1350 MHz default, rerun the installer
without `--memory-clock`. The current clock limit may remain active until reboot.
For an immediate return to driver defaults, run `--reset` before reinstalling.
This resets all OverDrive edits on the selected cards.

An optional `--fan-curve`
takes comma-separated `Celsius:PWM_percent` pairs, one per point shown in
`/sys/bus/pci/devices/<PCI_ADDRESS>/gpu_od/fan_ctrl/fan_curve`. Omitting the
option on a rerun restores automatic fan control on previously customized
cards that remain selected.

Before removing cards from the selection, reset the saved targets. This also
disables automatic startup and restores driver defaults, including other
OverDrive edits on those cards. Use `--gpus all` with `--reset` to rediscover
the targets instead. If a write fails during application, the service tries to
restore defaults on every card it has already touched. Check the journal for
reset errors.

```bash
sudo bash install-gpu-undervolt.sh --reset
```

---

# Automated Installation on an Ubuntu VM

If the AMD driver is already installed and `rocminfo` detects the GPU,
use [install_ai_stack.sh](install_ai_stack.sh) to install the remaining packages
and deploy the stack:

```bash
sudo bash /path/to/ai-stack/install_ai_stack.sh --host 192.168.1.50
```

Replace the IP address with the Ubuntu VM's IP or DNS name. The installer uses
its own directory as the source and deploys to `/opt/ai-stack`. It installs
Docker, Compose, Buildx and AMD Container Toolkit, creates credentials and TLS,
builds llama.cpp locally or pulls the selected RDNA Boosts GPU image, builds ComfyUI with ROCm, downloads
every chat preset, the Qwen image assets and any selected Wan video weights,
checks startup and enables systemd autostart.
Only files listed in `scripts/deployment_files.txt` are copied into `/opt/ai-stack`.
Installer scripts, setup helpers, templates and documentation stay in the
source tree. Runtime Python programs remain installed because services need them.
Keep the source tree outside the deployment directory for updates and maintenance.
See [INSTALL.md](INSTALL.md) for prerequisites, options and rerun behavior.

For an installation created by the script, include its generated override in
manual Compose commands:

```bash
cd /opt/ai-stack
sudo docker compose -f docker-compose.yml -f compose.install.yml ps
```

The override references GPU and llama.cpp build parameters from `.env`. Both
installation paths use the supplied `ai-stack.service`, which starts existing
images without building, pulling or downloading models. Upgrades from another
source directory use `--update-files` to back up and replace managed files;
see [INSTALL.md](INSTALL.md).

---

# Install Docker

## Add Docker's Official GPG Key

```bash
sudo apt update
sudo apt install ca-certificates curl

sudo install -m 0755 -d /etc/apt/keyrings

sudo curl -fsSL \
https://download.docker.com/linux/ubuntu/gpg \
-o /etc/apt/keyrings/docker.asc

sudo chmod a+r /etc/apt/keyrings/docker.asc
```

---

## Add Docker Repository

```bash
sudo tee /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
```

---

## Install Docker

```bash
sudo apt update

sudo apt install \
docker-ce \
docker-ce-cli \
containerd.io \
docker-buildx-plugin \
docker-compose-plugin
```

---

## Update User Group Membership

Add the user to the Docker group:

```bash
sudo usermod -aG docker $USER
```

Log out and back in afterward.

---

# Install the AMD Container Toolkit

Docker must already be installed before configuring its AMD runtime.

```bash
sudo install -m 0755 -d /etc/apt/keyrings
wget -qO- https://repo.radeon.com/rocm/rocm.gpg.key \
  | gpg --dearmor \
  | sudo tee /etc/apt/keyrings/rocm.gpg >/dev/null
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/rocm.gpg] https://repo.radeon.com/amd-container-toolkit/apt/ $(. /etc/os-release && echo "$VERSION_CODENAME") main" \
  | sudo tee /etc/apt/sources.list.d/amd-container-toolkit.list
sudo apt update
sudo apt install amd-container-toolkit
sudo amd-ctk runtime configure
sudo systemctl restart docker
```

Verify that Docker knows the AMD runtime:

```bash
docker info | sed -n '/Runtimes/p'
```

The output must list `amd`. The Compose services `llama-cpp`, `comfyui` and
`llama-metrics-discovery` all require this runtime.

---

# Optional: Test the GPU with Ollama

Ollama is not used by the Compose stack. Install it only if a separate GPU
smoke test is useful:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama run llama3
```

Stop Ollama after the test so that it does not reserve GPU memory needed by
llama.cpp.

---

# Deploy the AI Stack

## 1. Install the Repository

The supplied Compose file and systemd unit use `/opt/ai-stack` by default.
Copy only the deployment manifest entries. Keep the complete source tree at a
separate location for installer runs and setup helpers:

```bash
sudo mkdir -p /opt/ai-stack
sudo rsync -ar --files-from=/path/to/ai-stack/scripts/deployment_files.txt /path/to/ai-stack/ /opt/ai-stack/
cd /opt/ai-stack
```

## 2. Configure Environment and Secrets

Create the local environment file:

```bash
sudo test -e .env || sudo install -m 600 /path/to/ai-stack/.env.example .env
sudo nano .env
```

At minimum, replace these example values:

- `LLAMA_CPP_API_KEY`: key used by Open WebUI and installation checks.
- `GRAFANA_ADMIN_PASSWORD`: initial Grafana administrator password.
- `GRAFANA_SECRET_KEY`: stable random encryption key; see [SECURITY.md](SECURITY.md) before upgrading existing databases.
- `COMFYUI_AUTH_USER` / `COMFYUI_AUTH_PASSWORD`: separate ComfyUI HTTPS login.
- `SEARXNG_SECRET`: random secret generated with `openssl rand -hex 32`.
- `PUBLIC_IP_OR_DOMAIN` sets the primary hostname or IPv4 address used in generated links.
- `PUBLIC_ALIAS_ORIGINS` lists additional HTTPS origins, e.g. `https://ai.home.arpa:8443,https://ai:8443`. The installer accepts the same names via `--host-aliases ai.home.arpa,ai`.
- `HF_TOKEN`: Hugging Face token, when the selected model requires one.

llama.cpp reads its key from a Docker secret rather than directly from `.env`.
The value in `config/llama-cpp/api-key.txt` **must be identical** to
`LLAMA_CPP_API_KEY` in `.env`:

```bash
sudo test -e config/llama-cpp/api-key.txt || sudo install -m 600 /dev/null config/llama-cpp/api-key.txt
sudo nano config/llama-cpp/api-key.txt
sudo chown root:root .env config/llama-cpp/api-key.txt
sudo chmod 600 .env config/llama-cpp/api-key.txt
sudo setfacl -m u:65534:r config/llama-cpp/api-key.txt
```

Prometheus also reads this secret and runs as UID 65534. The ACL above grants
that UID read access while keeping `.env` readable only by root. File-backed
Compose secrets use the host file permissions; root/docker ownership with mode
640 alone does not grant access to Prometheus.

### Select Models and GPU Settings

The router presets are defined in `config/llama-cpp/models.ini`. Each section is
a model ID accepted by the OpenAI-compatible API. The installer prefetches every
preset, including MTP heads and automatically selected vision projectors, into
`data/llama-cpp`. Both bundled presets use `load-on-startup = true`. Each router starts loading
its model from the local cache at startup. For manual setup or after adding presets,
build the images and run:

```bash
sudo python3 /path/to/ai-stack/scripts/download_models.py --root /opt/ai-stack --plan
sudo python3 /path/to/ai-stack/scripts/download_models.py --root /opt/ai-stack
```

The second command downloads chat presets, the three Qwen image assets and, with
`WAN_VIDEO=on`, the Wan weights, tokenizer and pipeline configuration. It uses
`llama download` in the same image and cache as the router, without starting
inference. A recent llama.cpp version with the unified `llama` application and
`download --mtp` support is required; the Dockerfile checks the application at
build time. Download failures stop installation. Rerun to reuse completed files
and resume partial downloads. Changing image models also requires matching
workflows and an updated image download manifest; a mismatch fails explicitly.

Both running routers can also download models through their own outbound
bridges. They keep the same writable cache and optional `HF_TOKEN` as the
installer. Prefetch startup models before enabling the boot service. See
[Docker networks](CONFIGURATION.md#docker-networks) for the access boundaries.

Review the following settings before deployment:

- Change `config/llama-cpp/models.ini` to select other models or quantizations.
- Set `LLAMA_CPP_MODELS_MAX` in `.env` if more than one model may stay loaded.
- Set `AMD_VISIBLE_DEVICES` and `GPU_INDEX` when the VM exposes multiple GPUs.
- llama.cpp sizes Big's context at model load. Set `LLAMA_CPP_SMALL_CTX_SIZE`
  in `.env` to choose Small's context in tokens (default 32,768 on CPU and GPU).
- `COMFYUI_URL` defaults to `http://comfyui:8188`. ComfyUI shares `comfyui-net`
  with the VRAM coordinator. If ComfyUI is unavailable, automatic VRAM discovery
  can fall back to AMD SMI, ROCm SMI, or sysfs.

### Concurrent chats in Open WebUI

`LLAMA_CPP_PARALLEL=4` (the template default) allows four requests to the same main-router model to
run concurrently, including separate chats from the same user. Continuous
batching is explicitly enabled. Coding, Allround and Creativ share this model
and its slots; extra requests wait for a free slot. `LLAMA_CPP_MODELS_MAX=1`
limits loaded models, not concurrent requests to that model.

The previous configuration hardcoded `--parallel 1`, serializing requests.
The Small router uses one slot, so its title, tag and other background tasks
may queue independently.

Big's slots share the unified KV cache. After the main router loads Big,
check `docker compose logs llama-cpp` for the effective context size. See the
[llama.cpp server options](https://github.com/ggml-org/llama.cpp/tree/master/tools/server).

For an existing deployment, copy the updated Compose file and add
`LLAMA_CPP_PARALLEL=4` to its `.env` to use the template default. The installer also backfills this variable
from `.env.example` during updates. Then, on the GPU host in the deployment
directory, apply the configuration when current requests have finished:

```bash
sudo docker compose --env-file .env config --quiet
sudo docker compose up -d --no-deps --force-recreate llama-cpp
```

For installer-managed deployments, include
`-f docker-compose.yml -f compose.install.yml` in both commands. A simple
`restart` does not apply changed arguments; no image rebuild is required for
this setting. Warm up the model, then start long answers in two separate chats
using the same account. Verify overlapping generation and two active slot IDs
in `docker compose logs -f llama-cpp`. If they still serialize, check the loaded
model's effective arguments and any per-model `parallel` override before
investigating Open WebUI. Runtime verification requires the deployed GPU host.

The bundled ComfyUI image releases models and execution/allocator caches inside
its prompt worker **before** publishing history and the final `executing` event.
Open WebUI waits for that event before returning the generated image. This avoids
starting the next chat model load while ComfyUI still holds the previous job's
GPU allocations. The same handoff runs after image edits and failed executions;
image outputs and the original success/error status are preserved. Cleanup
failures are logged without terminating the worker or discarding the image.
With the default single active workflow, each image job reloads its models,
including consecutive queued images. If concurrent workflows are explicitly
enabled, the async worker defers shared cleanup until the last active workflow
finishes. Earlier completions can then arrive while another workflow still uses
the GPU.

This is a guarded build-time patch of the ComfyUI worker in
`comfyui_rocm.dockerfile`. It supports the serial `prompt_worker` and the
asynchronous `prompt_worker_loop` introduced in ComfyUI 0.48. An incompatible
completion call stops the build. The patch uses ComfyUI's own unload, executor reset,
garbage collection and synchronized allocator cleanup operations.

The coordinator remains a fallback for external/unpatched ComfyUI instances.
It requests full cleanup immediately when an observed busy queue becomes empty;
a new job clears the previous release's cooldown. At startup, or without an
observed job, it waits `COMFYUI_IDLE_UNLOAD_SECONDS` (default 5 seconds).
This works even when llama.cpp is unavailable and does not require VRAM pressure.
Set this value to `0` to disable the coordinator's proactive idle unloading;
this does not disable the bundled image's completion handoff. Running or queued
jobs prevent coordinator cleanup. When llama.cpp is observed loading, aggressive
cleanup is requested for idle ComfyUI regardless of the reserve threshold.
Retries within the same idle period retain `VRAM_COOLDOWN_SECONDS`, including
after errors. Pressure-driven soft cleanup can escalate after
`VRAM_AGGRESSIVE_DELAY_SECONDS` without waiting for that cooldown.
ComfyUI's unused PyTorch reservations are excluded from externally free VRAM.

After copying the updated Dockerfile and coordinator to the GPU host, apply this
fix from `/opt/ai-stack` (a container restart alone does not install the worker patch):

```bash
sudo python3 /path/to/ai-stack/scripts/lock_images.py --root "$PWD" --prepare-builds
sudo docker compose -f docker-compose.yml -f compose.install.yml build comfyui
docker compose up -d --no-deps --force-recreate comfyui llama-metrics-discovery
docker compose logs --since=10m comfyui llama-metrics-discovery llama-cpp
```

Verify chat → image → chat, then repeat with an image edit. ComfyUI should log
`AI stack: ComfyUI VRAM released before completion` before returning the image;
the next chat request should load successfully without GPU allocation errors.
If `VRAM handoff failed` appears, inspect that traceback and the GPU memory state.
This handoff orders completion of an image before the subsequent chat; it does
not serialize simultaneous requests from multiple clients or guarantee that a
model/context fits the GPU. Persistent load failures need llama.cpp/ROCm logs.

Sources: [ComfyUI worker](https://github.com/Comfy-Org/ComfyUI/blob/v0.34.0/main.py),
[ComfyUI memory management](https://github.com/Comfy-Org/ComfyUI/blob/v0.34.0/comfy/model_management.py),
[Open WebUI completion handling](https://github.com/open-webui/open-webui/blob/main/backend/open_webui/utils/images/comfyui.py).

When ComfyUI has running or queued jobs and free VRAM falls below
`RESERVE_VRAM_MB` (or usage reaches `VRAM_THRESHOLD_PCT`), the coordinator also
unloads idle llama.cpp models via authenticated `POST /models/unload`. It checks
the model's slots again before unloading; busy models and loading models are
protected, and unavailable or invalid status data prevents unloading. At most
one model is unloaded per check, followed by a fresh VRAM measurement on the
next check. Each model's unload attempts, including failures, are rate-limited
by `VRAM_COOLDOWN_SECONDS`. Successful requests appear as `llama_unloads` in
`/stats`. The existing router autoload reloads a model on its next request.

This is polling, not a load barrier: ComfyUI acknowledges `/api/free` asynchronously,
so simultaneous jobs or loading immediately after image generation can still race.
The coordinator does not delay either service's requests or guarantee that a model fits.
A new llama.cpp request can race with the slot check and unload; protecting
requests atomically would require a shared admission barrier. The reserve is a
fixed threshold, not an estimate of a ComfyUI workflow's memory requirements.
Check actual VRAM with `amd-smi` after the release request appears in
`sudo docker compose logs --tail=100 llama-metrics-discovery`.
After updating these files on the GPU host, apply with
`sudo docker compose up -d --no-deps --force-recreate llama-metrics-discovery`;
no ComfyUI image rebuild is needed for this coordinator change.

`.env` is the central deployment configuration. `.env.example` lists every
supported Compose variable, grouped by service, with its default/example value.
Compose contains no duplicate fallback values: missing required variables stop
validation with a message naming the variable. `HF_TOKEN` may be empty.
Internal service URLs, container paths and fixed security settings remain in
Compose; all `environment` blocks use explicit key/value mappings. The entire
`.env` is never injected into every container.

Keep `.env` private (`chmod 600`); it and installer backups are excluded from Git
and the Docker build context. Keep llama.cpp's file-backed API secret synchronized
as described above. Single-quote literal secrets containing `$` or `#`; never
source `.env` as a shell script. Ordinary Compose commands allow exported shell
variables to override `.env`; the installer clears the parent environment.
See [Docker's environment-variable guidance](https://docs.docker.com/compose/how-tos/environment-variables/best-practices/).

For an existing deployment, update the source tree (including `.env.example`,
`docker-compose.yml` and the installer), then rerun the installer: it adds missing template values to
`.env`, preserves existing values, and generates missing credentials. Its file
copy step requires `--update-files` when managed target files differ; replaced
files are backed up in `.installer-backups/`. Deployment data, credentials and
TLS certificates are retained. For manual migrations, merge the
missing keys from `.env.example` into `.env` before running Compose. Use
`docker compose --env-file .env config --quiet` to validate without printing
credentials. Environment changes require container recreation (`up -d`), and
build-argument changes require rebuilding the relevant image. Open WebUI may
retain admin settings in its database; update those through its admin settings.

## 3. Create a TLS Certificate

NGINX will not start unless both files below exist:

- `config/nginx/certs/nginx.crt`
- `config/nginx/certs/nginx.key`

The installer makes `config/nginx/certs` writable by other local users, with
the sticky bit set so users cannot remove or rename files owned by someone else.
Create or copy the certificate pair there using the exact filenames above.

For a local installation, create a self-signed certificate:

```bash
sudo openssl req -x509 -nodes -newkey rsa:4096 -days 365 \
  -keyout config/nginx/certs/nginx.key \
  -out config/nginx/certs/nginx.crt \
  -subj "/CN=localhost" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
sudo chmod 600 config/nginx/certs/nginx.key
sudo chmod 644 config/nginx/certs/nginx.crt
```

Browsers will warn about this certificate. For remote or production access,
use a trusted certificate whose subject alternative names cover `PUBLIC_IP_OR_DOMAIN`
and every host in `PUBLIC_ALIAS_ORIGINS`. Use DNS SANs for names and IP SANs for
IPv4 addresses. Configure DNS separately for each network.

## 4. Set Persistent-Volume Permissions

The containers do not all run under the same UID. Apply ownership before the
first start:

```bash
sudo mkdir -p data/{grafana,prometheus,openwebui,llama-cpp,searxng}
sudo install -d -m 0750 -o 65534 -g 65534 data/search-gateway
sudo mkdir -p data/comfyui/{input,output,user,models,custom_nodes}

# Grafana (UID 472)
sudo chown -R 472:0 data/grafana config/grafana

# Prometheus (nobody, UID/GID 65534)
sudo chown -R 65534:65534 data/prometheus

# Open WebUI, llama.cpp, and ComfyUI
sudo chown -R root:root data/openwebui data/llama-cpp data/comfyui config/llama-cpp

sudo find data -type d -exec chmod 750 {} \;
sudo find data -type f -exec chmod 640 {} \;
sudo find config/grafana -type d -exec chmod 755 {} \;
sudo find config/grafana -type f -exec chmod 644 {} \;
sudo find config/llama-cpp -type d -exec chmod 755 {} \;
sudo find config/llama-cpp -type f -exec chmod 644 {} \;
sudo chown root:root .env config/llama-cpp/api-key.txt
sudo chmod 600 .env config/llama-cpp/api-key.txt
sudo setfacl -m u:65534:r config/llama-cpp/api-key.txt
sudo chmod 600 config/nginx/certs/nginx.key
```

## 5. Build the application images

`llama-cpp`, `comfyui`, `openwebui` and `playwright` have Compose build definitions.
Open WebUI uses a Docker Hub base image plus a pinned Pandoc binary wheel; see
[Open WebUI document conversion](INSTALL.md#open-webui-document-conversion). The local llama.cpp
image is tagged `llama_cpp_rocm:latest` or `llama_cpp_vulkan:latest` according
to `LLAMA_CPP_BACKEND` in `.env` (default `rocm`). For installer-managed updates
see [GPU image selection](INSTALL.md#choose-the-llamacpp-gpu-image) for the prebuilt
RDNA Boosts option and [backend selection](INSTALL.md#choose-the-llamacpp-gpu-backend) for local builds. For a manual
build, determine the GPU target with `rocminfo`, then build with
`ROCM_GFX_TARGETS` and `LLAMA_CPP_REF` set in `.env`:

```bash
sudo nano .env
sudo python3 /path/to/ai-stack/scripts/lock_images.py --root "$PWD" --prepare-builds
sudo docker compose -f docker-compose.yml -f compose.install.yml build llama-cpp llama-cpp-small comfyui openwebui
# Derive the browser version from that freshly built WebUI image.
sudo python3 scripts/prepare_playwright.py --root "$PWD"
sudo docker compose -f docker-compose.yml -f compose.playwright.json build playwright
sudo docker compose pull web-egress
sudo python3 scripts/verify_playwright.py --root "$PWD"
```

Set `ROCM_GFX_TARGETS` to the detected GPU target and `LLAMA_CPP_REF` to a tested
llama.cpp commit or tag. The base Compose file maps both build arguments from
`.env`. The preparation step writes the resolved source commits to
`compose.install.yml`. Include this file when rebuilding to reuse cached layers.
The installer prepares it automatically on every update.

The isolated Playwright browser is also built locally. Its package version and
upstream base-image digest are generated from the actual WebUI image; never rebuild
it with guessed versions. The browser has no direct external route and uses a
public-only proxy. See [browser configuration and security boundaries](CONFIGURATION.md#remote-playwright-web-loader).
The installer automates this sequence. For manual upgrades, recreate WebUI/browser/
proxy, run `python /etc/openwebui/apply_openwebui_parameters.py --browser-loader-only`
inside WebUI, then restart WebUI to clear cached saved settings.

ComfyUI defaults to ROCm 10.2.0, Ubuntu 26.04, PyTorch 2.15.0 and Python 3.14,
with the latest stable ComfyUI release. Its container uses the AMD runtime and is attached
only to the internal `comfyui-net`; install dependencies during the image build
and place models in the host's persistent model directories. The Dockerfile
provides a health check against `/api/system_stats`.

The large ROCm base image makes the first build take some time and disk space.
Before building, the installer resolves the latest stable ComfyUI release and
the configured GGUF node revision to immutable commits. To refresh the commits
and rebuild a manual deployment from its working directory, run:

```bash
sudo python3 /path/to/ai-stack/scripts/lock_images.py --root "$PWD" --prepare-builds
sudo docker compose -f docker-compose.yml -f compose.install.yml build --pull comfyui
sudo docker compose up -d --no-deps comfyui
```

Reusing the prepared override rebuilds the same sources. The inventory records
their commits when you run the image-lock step. A plain build without the
override still resolves moving sources with caching disabled. The guarded VRAM
handoff patch stops the build if an upstream worker change is incompatible.
The ROCm base image remains controlled by `COMFYUI_ROCM_PYTORCH_IMAGE` in `.env`.
Do not
replace the ROCm-provided Torch packages with packages from the regular PyPI
index; that can silently remove GPU support.

ComfyUI data is persistent under `data/comfyui/`. Put checkpoints in
`data/comfyui/models/checkpoints/`, VAEs in `data/comfyui/models/vae/`, LoRAs in
`data/comfyui/models/loras/`, and custom nodes in
`data/comfyui/custom_nodes/`.

### GGUF Models in ComfyUI

The image includes [ComfyUI-GGUF](https://github.com/leejet/ComfyUI-GGUF)
and its Python dependencies. Bundled nodes live in
`/opt/comfyui-bundled-nodes` and are registered through ComfyUI's
`extra_model_paths.yaml`, so the persistent `custom_nodes` mount does not hide
them. No download or dependency installation is needed at container startup.
Do not also install ComfyUI-GGUF in `data/comfyui/custom_nodes/`, as that would
load a second copy.

- Put diffusion GGUF models in `data/comfyui/models/unet/`.
- Put GGUF text encoders in `data/comfyui/models/text_encoders/`.
- In the workflow, use **Unet Loader (GGUF)** instead of **Load Diffusion Model**,
  and the appropriate **CLIPLoader (GGUF)** node for GGUF text encoders.
- Use models supported by ComfyUI-GGUF; llama.cpp chat GGUF models are not
  interchangeable with diffusion models.

After updating the stack files, rebuild and recreate ComfyUI on the GPU host:

```bash
sudo python3 /path/to/ai-stack/scripts/lock_images.py --root "$PWD" --prepare-builds
sudo docker compose -f docker-compose.yml -f compose.install.yml build comfyui
sudo docker compose up -d --no-deps comfyui
sudo docker compose logs --tail=100 comfyui
sudo docker compose exec -T comfyui python3 -c 'import json, urllib.request; nodes = json.load(urllib.request.urlopen("http://localhost:8188/api/object_info")); assert "UnetLoaderGGUF" in nodes and "CLIPLoader" in nodes and "TextEncodeQwenImage21" in nodes; print("GGUF loaders available")'
```

`COMFYUI_GGUF_REF` defaults to `main`; set it to a commit SHA in `.env` for
reproducible builds. To refresh `main`, repeat the preparation and build commands above.

## 6. Validate and Start

Validate interpolation and syntax before creating containers:

```bash
sudo docker compose config --quiet
sudo docker compose up -d
sudo docker compose ps
```

Monitor the first start:

```bash
sudo docker compose logs -f llama-cpp comfyui nginx openwebui
```

Press `Ctrl+C` to stop following logs; the containers keep running. The main and
Small routers load their configured models at startup.
Use the model ID exactly as returned by the API or as written in the section
header of `models.ini`.

## Prompt caching

Both llama.cpp services explicitly enable `--cache-prompt`. The four workspace
presets send `cache_prompt: true` through Open WebUI's `custom_params`. New
presets receive the option during initialization. Existing managed presets get a
one-time migration tracked by `ai_stack.model_presets.prompt_cache_v1`; it changes
only cache settings and preserves edited prompts, names, sampling values, other
custom parameters and grants. A conflicting legacy top-level `cache_prompt` is
removed. A later manual override is preserved on ordinary restarts; explicitly
rerunning the preset script reapplies caching with the other managed defaults.

After deploying the updated Compose file and preset script on the GPU host:

```bash
sudo docker compose up -d --no-deps llama-cpp llama-cpp-small
sudo docker compose restart openwebui
```

The startup helper runs the migration after backend readiness. Check its logs for
`Prompt caching enabled for all four model presets.` on an existing installation.
The llama.cpp build must support `--cache-prompt`; if an older image rejects it,
rebuild the llama.cpp image using a supported revision before recreating services.
No ComfyUI rebuild is needed for this change.

This reuses a matching token prefix, including a stable system prompt, while the
model process is resident. It does not cache answers or persist state across
model unloads/restarts. The main router's one-model limit and the VRAM coordinator
can evict the process and its cache; both policies remain unchanged. The external
task model benefits from the server default even when its task requests do not
use a workspace preset. Dynamic source/tool/memory injection can reduce reuse;
web research, citations, memory and retrieval settings remain unchanged.

To verify live reuse, send consecutive requests to the same loaded model with an
identical system prompt and inspect `usage.prompt_tokens_details.cached_tokens`
on a non-streaming response from a build that reports it. A first request after
loading is expected to be uncached. Offline configuration tests do not establish
a live cache hit or measure latency.

References: [llama.cpp server caching](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
and [Open WebUI prompt caching](https://docs.openwebui.com/features/chat-conversations/prompt-caching/).

## 7. Install the systemd Service (Optional)

The included unit starts the stack after Docker and stops it during shutdown.
It requires `compose.gpu.yml` and `compose.image-lock.json`. On a manual
llama.cpp installation, run `sudo python3 /path/to/ai-stack/scripts/lock_images.py --root /opt/ai-stack`
after preparing all images. This creates an empty GPU override if absent.

```bash
sudo cp /path/to/ai-stack/ai-stack.service /etc/systemd/system/ai-stack.service
sudo systemctl daemon-reload
sudo systemctl enable --now ai-stack.service
sudo systemctl status ai-stack.service
```

The unit is fixed to `/opt/ai-stack`. If a different location is used, update
both `WorkingDirectory` in the unit and `AI_STACK_ROOT` in `.env` before
installing it.

The supplied unit uses `docker compose up -d --no-build --pull never` and stops
containers with `docker compose stop`. Complete the builds, pulls and model
downloads before enabling it. Its startup timeout is 300 seconds. It uses the
base Compose file; the compatibility override contains the same build settings.
For a custom deployment path, also update the absolute `--env-file` arguments.

---

# Access the Stack

NGINX publishes the main stack endpoints to the VM host:

- Open WebUI: `https://<host>:8443/`
- Grafana: `https://<host>:8443/grafana/` (user `admin`)
- OpenAI-compatible API: `https://<host>:8443/v1/`
- llama.cpp health: `https://<host>:8443/health`

ComfyUI is available through the same NGINX reverse proxy and TLS certificate:

- ComfyUI: `https://<host>:8444/` (separate HTTPS Basic authentication)

Its native port 8188 is available only on the internal Docker network. Change
`COMFYUI_HTTPS_PORT` in `.env` if port 8444 is already occupied. The certificate
must contain the hostname used to open both HTTPS endpoints.

HTTP on port `8080` redirects to HTTPS on port `8443`. Ports `8000`, `8188`,
`8080` (container), `9090`, and `3000` are intentionally not published
directly.

Example API checks with a self-signed certificate:

```bash
LLAMA_CPP_API_KEY=$(sudo cat config/llama-cpp/api-key.txt)
curl -k https://localhost:8443/health
curl -k \
  -H "Authorization: Bearer $LLAMA_CPP_API_KEY" \
  https://localhost:8443/v1/models
```

Example chat request (replace the model ID if `models.ini` was changed):

```bash
curl -k https://localhost:8443/v1/chat/completions \
  -H "Authorization: Bearer $LLAMA_CPP_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "Big",
    "messages": [{"role": "user", "content": "Say hello."}],
    "max_tokens": 32
  }'
```

---

# Validation and Tests

No automated test suite is included in this source tree.

The repository provisions the Prometheus datasource and the **llama.cpp Monitoring**
dashboard in `config/grafana/provisioning/dashboards/files/llamacpp-monitoring.json`.
Its UID is `llamacpp-monitoring`. The dashboard provider scans the mounted
directory every 30 seconds and disables UI updates. On existing deployments,
the installer’s `--update-files` option archives the retired dashboard file
so Grafana removes the old provisioned dashboard.

Prometheus loads `config/prometheus/rules.yml` and scrapes both its own endpoint
and the coordinator's `/metrics`, in addition to loaded llama.cpp models. Router
availability is monitored even when no model is loaded. Rules cover failed
scrapes, router availability, a stalled coordinator, low busy throughput and
queue pressure. The dashboard uses currently supported llama.cpp metrics.
No NGINX exporter or Alertmanager is included: rules are evaluated locally, but
external notifications require an Alertmanager deployment and configuration.

Validate the Compose configuration using the configured deployment `.env`:

```bash
cd /opt/ai-stack
sudo docker compose config --quiet
```

The installer performs this validation automatically. The quiet mode does not
print resolved credentials or start services.

Offline checks do not validate GPU inference. On the deployed host, also run:

```bash
sudo docker compose exec -T nginx nginx -t
sudo docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
```

---

# Open Terminal in Open WebUI

Open WebUI connects to `http://terminals:3000` as a machine orchestrator.
The stack provisions a user-scoped template named **Open Terminal** and assigns
it to Coding. WebUI supplies the authenticated user and template ID during tool
discovery and execution. Each user's container starts on first use. Home
directories persist under `data/terminals/terminals/`. Idle cleanup is
disabled and no scheduled reset is installed. Access remains restricted to the
`Terminal-Zugriff` group and administrators.

The orchestrator alone mounts the Docker socket (host-level privileges); user
containers have no socket. The dedicated `ai-stack-terminals` network provides
outbound access without host-published terminal ports. The existing
`OPEN_TERMINAL_API_KEY` authenticates WebUI to Terminals; `TERMINALS_VERSION` and
`OPEN_TERMINAL_VERSION` select orchestrator and worker images respectively.
The installer pulls the configured worker image before starting the stack,
including with `--no-start`. For templates that select a custom image, pre-pull
that image separately if needed.
Upstream requires an Enterprise License for organizational/commercial production
use: see [Terminals](https://github.com/open-webui/terminals).

Upgrade with the installer `--update-files`. It disables the legacy reset timer.
Before a manual upgrade, disable and stop `ai-stack-terminal-reset.timer` and
`ai-stack-terminal-reset.service`. Stop and remove the old `open-terminal`
container without deleting `data/open-terminal`; old shared files are retained
there and are not automatically assigned to any user. Recreate `terminals` and
`openwebui`, run `config/openwebui/apply_open_terminal.py` inside WebUI, then restart
WebUI to migrate saved connections. Preserve the existing API key. Pre-pull the
configured worker image on the deployment host before first use.

Verify with two authorized accounts: create a file with one account, confirm it
is absent for the other, then restart the service and confirm each user's files
remain. Runtime verification requires the deployment host.

# Web Search with SearXNG

Open WebUI uses the internal endpoint
`http://search-gateway:8080/search?q=<query>&format=json`. The bundled Python
gateway schedules requests through SearXNG. SearXNG has outbound internet
access through `egress-net` and shares the internal `search-net` with the gateway
and Open WebUI. SearXNG has no published host port or NGINX route.
JSON responses are enabled in
`config/searxng/settings.yml`; the limiter is disabled for this internal service,
so no Valkey service is needed. Do not expose it publicly with this configuration.
Configuration and cache persist in `config/searxng/` and `data/searxng/`.
The container manages ownership of these two directories at startup.

The search profile explicitly retains ten engines from the upstream defaults:

| Search type | Engines | Selection |
| --- | --- | --- |
| General web | Google, Brave, DuckDuckGo (rotating) | Default |
| Encyclopedia | Wikipedia | `!wp` or `engines=wikipedia` |
| News | Brave News, DuckDuckGo News, Google News | `!news` or `categories=news` |
| IT | GitHub, Stack Overflow | `!it`, `!gh`, or `!st` |
| Science | arXiv | `!science` or `!arx` |

Wikipedia returns ordinary result entries so Open WebUI can consume them.
Specialist sources are available when the submitted search query selects them;
Open WebUI does not automatically route each question to these categories.
Other SearXNG engines are excluded by `keep_only`, including image/video,
shopping and file-search providers. Their sites can still appear in general
web results. To add a provider, add its exact upstream name to `keep_only`
and configure it under `engines` if necessary. Also update the gateway
`POOLS`/`FAMILIES` allowlist in `config/search-gateway/gateway.py`.

Google is explicitly enabled, overriding its upstream disabled default; Google
News is limited to the news category. Validate both from the deployment server,
since availability and CAPTCHA responses depend on the outgoing IP.
Bing and Qwant are not forced on (currently disabled upstream).
Startpage is currently marked inactive upstream because of its proof-of-work
CAPTCHA. These choices follow the
[upstream engine configuration](https://github.com/searxng/searxng/blob/master/searx/settings.yml);
review them when upgrading. They are a conservative baseline, not a benchmark
of engine availability from your server's IP address.

The private gateway selects exactly one engine per upstream request. It rotates
Google, Brave and DuckDuckGo for general searches; news, IT and science use their
own pools. It tries at most one additional eligible engine on errors or empty
results, then returns results, a genuine empty response, or HTTP 503 if providers
are unavailable. Wikipedia is available explicitly rather than mixed into every
web search. Engine weights in SearXNG do not control this rotation.

Settings live in `config/search-gateway/settings.toml`:

| Setting | Default | Purpose |
| --- | --- | --- |
| `global_gap` + `jitter` | 4 + 0–2 seconds | Minimum pause after an upstream call, shared across all users |
| `provider_gap` | 20 seconds | Minimum pause for one provider, shared by its web/news engines |
| `cooldown` | 900 seconds | First CAPTCHA, denied-access or rate-limit pause |
| `transient_cooldown` | 60 seconds | First timeout/other engine-error pause |
| `max_cooldown` | 21600 seconds | Maximum exponential engine-error pause (6 hours) |
| `attempts` | 2 | Maximum different engine attempts for one search |
| `timeout` / `request_budget` | 12 / 40 seconds | Per-call timeout / scheduling budget including queue wait |
| `queue_size` | 8 | Maximum admitted searches including the active search |
| `cache_size` | 128 | Maximum in-memory cached queries |
| `cache_ttl` / `news_cache_ttl` | 300 / 120 seconds | Successful web/news result lifetime |
| `empty_cache_ttl` | 30 seconds | Lifetime of a successful empty result |

One upstream request is active at a time. Concurrent identical queries reuse the
first successful response. The cache distinguishes language, time range, SafeSearch,
page and engine selection. Cached results are shared across local users, never
persisted, and cleared on restart. Query text is not written to logs or metrics.
Only provider timestamps and failure counts persist in `data/search-gateway`;
cooldowns and spacing survive restarts. Do not delete that state to reset blocks.
A process lock prevents two schedulers sharing that state. Run one replica only;
independent replicas cannot share an in-memory queue or provider budget.

When the queue is full the gateway returns HTTP 429; exhausted budgets or blocked
providers return HTTP 503, with `Retry-After`. Backend-wide failures stop the
request without trying additional engines and honor backend `Retry-After`.
Engine errors in SearXNG JSON pause that provider; repeated failures exponentially
increase its pause. The other provider's first request is still globally paced.
There is no CAPTCHA solver, proxy rotation, browser impersonation or guarantee
against blocking. Spacing and cache reduce traffic, not provider restrictions.

Both GET and form-encoded POST `/search` return SearXNG-compatible JSON. Supported
parameters: `q`, `format=json`, one `categories` value (`general`, `news`, `it`,
`science`), `engines` (comma-separated allowlisted candidates), `language`,
`time_range`, `safesearch` and `pageno`. Open WebUI's inert `theme=simple` and
`image_proxy=0` defaults are accepted. Categories are resolved to candidate engines
inside the gateway; only the single selected engine is sent to SearXNG to avoid
its additive engine/category selection. Engine lists are candidates for rotation,
not parallel fan-out. Pagination above page 1 requires one explicit engine.
A recognized shortcut such as `!news`, `!gh`, `!wp` or `!google_news` can select a
pool/engine instead of the selection parameters. Multiple/conflicting shortcuts,
external redirect bangs, unknown parameters and inline language/timeout controls
are rejected with HTTP 400. Use the `language` parameter for language selection.
This keeps query syntax from bypassing the scheduler. Direct SearXNG calls bypass
all gateway pacing; application integrations should use the gateway URL.

Prometheus scrapes `/metrics` internally, including calls, cache hits, errors and
remaining provider cooldowns. `/healthz` only checks the gateway process, never
queries external engines. It does not certify that a provider currently works.
The Python standard library is sufficient; no extra package or paid API is used.

Searches use moderate SafeSearch where supported and German (`de`) by default.
Open WebUI sets `SEARXNG_LANGUAGE=de`; the gateway also maps missing, empty or
legacy `language=all` requests to `de`. Explicit languages such as `en` or `de-AT`
remain unchanged, as does `auto`. Cache keys use the effective language.
Autocomplete is disabled. SearXNG HTTP retries are explicitly disabled
(`outgoing.retries: 0`), with HTTP/2 enabled. This does not disable the gateway's
one fallback attempt to a different provider. Language changes and avoiding
retries do not guarantee that CAPTCHA or access-denied responses disappear.
The default engine timeout is 5 seconds, arXiv gets 8 seconds, and the maximum
request timeout is 10 seconds. Upstream error/CAPTCHA suspension behavior is
preserved. Engine weights remain equal; no domain is promoted unconditionally.
For a private instance with a few users, the query-generation prompt requests
at most one targeted query (or none when retrieval is unnecessary). Open WebUI
consumes up to five results per search and fetches up to two result pages
concurrently. Open WebUI concurrency is one per search operation; the gateway
adds the global queue and provider pacing across all users. The prompt is
not a hard request cap: agentic tool calls may perform additional searches.
These defaults reduce load but do not prevent upstream CAPTCHA or rate limits.

When updating an existing deployment, set `WEB_SEARCH_RESULT_COUNT=5`,
`WEB_SEARCH_CONCURRENT_REQUESTS=1` and `WEB_LOADER_CONCURRENT_REQUESTS=2` in its `.env`.
Copy the updated `config/openwebui/start.py` to apply the query-generation prompt.
Saved Open WebUI admin settings may also need updating. After copying the new
settings, apply them with `sudo docker compose restart searxng` and
`sudo docker compose up -d --force-recreate search-gateway openwebui`. Restart SearXNG explicitly:
changing a bind-mounted YAML file alone does not recreate its container.


For an existing installation, copy the updated `docker-compose.yml` and new
`config/searxng/settings.yml`, `config/search-gateway/gateway.py`,
`config/search-gateway/settings.toml` and updated Prometheus configuration into
the deployed stack. Add `SEARXNG_SECRET` to
its `.env`, using the output of `openssl rand -hex 32`. The updated installer
also generates missing secrets. Use `--update-files` to replace managed
configuration from an updated source tree, with backups.

From the deployment directory:

```bash
sudo docker compose config --quiet
sudo install -d -m 0750 -o 65534 -g 65534 data/search-gateway
sudo docker compose pull searxng search-gateway
sudo docker compose up -d searxng search-gateway openwebui
sudo docker compose restart prometheus
sudo docker compose ps searxng search-gateway
sudo docker compose exec -T openwebui python -c 'import json, urllib.request; r=json.load(urllib.request.urlopen("http://search-gateway:8080/search?q=searxng&format=json", timeout=60)); assert isinstance(r.get("results"), list); print("Results:", len(r["results"])); print("Unavailable engines:", r.get("unresponsive_engines", []))'
```

Wait for SearXNG and search-gateway to become healthy before running the search check. The health
check uses `/healthz` without sending searches to upstream engines. A JSON response
with no results may indicate upstream engine blocking; inspect the reported
unavailable engines and `docker compose logs searxng`.

For installer-managed deployments, add `-f docker-compose.yml -f compose.install.yml`
to these Compose commands. In existing Open WebUI installations, saved admin
settings can override environment defaults: enable **Web Search**, select
**searxng**, and replace any saved direct SearXNG or third-party gateway URL
with `http://search-gateway:8080/search?q=<query>&format=json` in
**Admin Settings → Web Search**. The installer does not overwrite custom saved
search endpoints, so this step matters for existing databases.
Enable web search in the chat as well.

References: [SearXNG container setup](https://docs.searxng.org/admin/installation-docker)
and [Open WebUI SearXNG integration](https://docs.openwebui.com/features/chat-conversations/web-search/providers/searxng/).

---

## Local video generation

The installer can add Wan 2.2 TI2V-5B to the existing ROCm ComfyUI service.
Choose `--wan-video on` when installing or updating. Both video workflows use the
[Unsloth Wan 2.2 TI2V-5B FP8 release](https://huggingface.co/unsloth/Wan2.2-TI2V-5B-FP8).
The bundled ComfyUI node loads the FP8 transformer, UMT5 text encoder and Wan VAE
on the selected ROCm GPU. Quantized linear weights stay in FP8 and each layer
converts its weights to BF16 on the GPU for multiplication. Transformer row scales
are applied during conversion. The VAE runs in BF16 with spatial tiling.
The GPU converts each decoded frame to NV12 and the Radeon hardware encoder
compresses it to H.264 through FFmpeg VAAPI. Packed frames pass through host
memory for upload to the encoder. Tokenization and MP4 muxing use the CPU.
The job log reports `h264_vaapi` and the selected render device on success.
ComfyUI sets `OPENBLAS_NUM_THREADS=1` for CPU operators.
The initial setting produces a silent MP4 at 1280 × 704,
24 fps and 49 frames (about two seconds), using 50 denoising steps and guidance scale 5. [Installation and download size](INSTALL.md#optional-local-video-generation)

Both video modes accept even widths and heights from 32 to 4096 pixels, subject to
available VRAM. For example, a 1280 × 720 request renders at 1280 × 736 on Wan's
32-pixel grid. The node crops eight pixels from the top and bottom before export.
For image-to-video it pads the starting frame at the same edges to preserve the framing.

Open WebUI waits up to 60 minutes for a video job, including time queued in ComfyUI.
To change the deadline, set `VIDEO_GENERATION_TIMEOUT` to a positive number of
seconds in the deployment `.env` and recreate Open WebUI and NGINX. The gateway
allows one additional minute of inactivity on the Open WebUI route. If a chat
times out, check `data/comfyui/output/video/` before submitting the job again:
ComfyUI can still finish and save the original clip.

1. Sign in as an admin, open a chat with **Image Generation** or **Allround**, enable **+ → Video** and
   select **Wan 2.2 · Text to Video**. Try “Generate a two-second clip of a
   sailboat crossing a lake.” The selected chat model calls the native video tool.
2. Select **Wan 2.2 · Image to Video**, attach a starting image and ask the model
   to animate it. The result should play in chat. Send a normal chat message
   afterwards to check the GPU handoff on your hardware.
3. For other users, grant **Video Generation** under their group's feature
   permissions and grant the same group access to each desired connection under
   **Admin Settings → Images & Videos → Videos**. The managed connections start
   private. A custom chat preset needs native tool calling and its video capability
   and built-in tool enabled.

ComfyUI also exposes both editor templates under **Workflows → ai-stack**.
Choose an input file for the image workflow. ComfyUI writes its MP4 outputs
under `data/comfyui/output/video/`. The job log reports the device used by all three model components.
While a Wan job is queued or running, the coordinator can unload an idle
main-router model when less than 20 GiB is free (`WAN_RESERVE_VRAM_MB=20480`).
The video node waits up to 15 seconds for the configured amount of free memory before loading. An allocation can still fail before memory is freed,
or while another request is using Big. For an out-of-memory retry, use the
bundled size and duration and finish other GPU jobs first.

[ComfyUI Wan workflows](https://docs.comfy.org/tutorials/video/wan/wan2_2) · [Open WebUI video generation](https://docs.openwebui.com/features/chat-conversations/image-generation-and-editing/video-generation/)

# Open WebUI defaults and Qwen image generation/editing

Open WebUI uses llama.cpp for chat and the internal ComfyUI service for images.
The separate `llama-cpp-small` service provides Small Q4_K_M for Open WebUI
tasks, configured in
`config/llama-cpp-small/models.ini`. It shares the model cache and uses the selected
GPU image source or a native CPU build. Its internal API is at `http://llama-cpp-small:8000/v1`.
No host port is published. Small loads at startup. Set
`LLAMA_CPP_SMALL_DEVICE` to `cpu` or `gpu` in `.env`, or choose it in the
installer. See [Small model settings](CONFIGURATION.md#current-wiring-to-keep-in-mind)
for the profile options. The VRAM coordinator monitors
only the main router and does not unload this separate service's model.

Enable Image Generation in the chat's integrations and use a chat model with
native tool calling and the image tool enabled. The selected model writes the
prompt and calls the image tool. ComfyUI renders the image with Qwen-Image-2.1.
For example, Allround uses Big for this call, while the selectable Image
Generation preset uses its own base model, Small.

Open WebUI uses Small as its external task model for titles, tags and similar
background work.
Task requests use backend sampling defaults, disable thinking via
`chat_template_kwargs.enable_thinking=false` and cap output at 2048 tokens.
The startup wrapper supplies `TASK_MODEL_PARAMS` for new databases;
`apply_qwen_images.py` persists the same settings as `task.model.params` for
existing installations. This requires Open WebUI with `TASK_MODEL_PARAMS` support.
The selectable workspace presets and llama.cpp model settings are unaffected.

The managed task templates in `config/openwebui/start.py` configure:

- Titles: approximately 3-6 words in the user's request language, ignoring code,
  quotations, attachments and assistant replies when detecting that language.
- Tags: 1-3 relevant tags using the same language rule, retaining technical names.
- Follow-ups: up to three useful suggestions in the latest user request's language,
  with no repeated questions or forced suggestions.
- Search queries: up to three distinct queries in the language best suited to
  authoritative sources, including English technical documentation and local sources.

These four templates are supplied for new databases and saved for existing ones by
`apply_qwen_images.py`. Deploy the updated `config/openwebui` files, run that helper
using the settings command below, and restart Open WebUI to apply them. Previously
saved chat titles are not renamed by this configuration change.

On upgrade, Open WebUI's startup helper disables the legacy image-prompt
rewrite task once and clears the previous bundled rewrite template if it is
still present. Custom templates and subsequent admin choices are preserved.
The installer also runs this migration before its Open WebUI restart.

Four additional Open WebUI workspace models are managed by `config/openwebui/apply_openwebui_parameters.py`.
At container startup a background helper waits for Open WebUI to be healthy and
for the first administrator account to exist. It then creates the four presets
automatically, normally within five seconds of signup. Refresh the browser to see
them. No manual setup command or restart is required after registration.

Successful initialization is recorded in the Open WebUI database under
`ai_stack.model_presets.initialized`. Subsequent container restarts and installer
runs leave later preset edits untouched. Failed or interrupted initialization is
retried; completion is recorded only after all four presets have been saved.
The helper exits after completion. Temporary errors are reported in container logs.
An existing database without this marker is initialized once on the next startup.
A separate `ai_stack.model_presets.public_read_v1` marker tracks the one-time
sharing migration. On the first startup with the updated script, existing managed
presets and their base models receive read access for all signed-in users, without
resetting edited prompts, sampling parameters, names, or ownership. Failed grants
are retried and the marker is saved only after all grants have been verified.
New installations receive the same grants during initialization. This requires
an Open WebUI version with the access-grants API.

Coding, Allround and Creativ inherit the Qwen4-35B-A3B Thinking Mode sampling
defaults from `[Big]` in `config/llama-cpp/models.ini`. Image Generation uses
the sampling defaults of Small. The next Open WebUI startup removes saved
sampling overrides from the four managed presets and from background task
parameters. This migration preserves edited prompts and output limits.
See the [Qwen4-35B-A3B model card](https://huggingface.co/Qwen/Qwen4-35B-A3B).

New chats use Allround by default through `DEFAULT_MODELS`. A user's own saved
default model takes precedence; the instance default is used when no personal
preference exists.

Coding receives an
English system prompt for software development without prescribing a programming
language. Its preset enables the Builtin Tools capability, native function calling,
and the configured Open Terminal by default. Code comments, docstrings, new identifiers, and developer-facing diagnostics
are written in English regardless of the input language; conversational explanations
follow the user's language. Existing interface names and requested localization
are preserved. The prompt is defined as `CODING_SYSTEM_PROMPT` in
`config/openwebui/apply_openwebui_parameters.py`. Image Generation receives the English
`IMAGE_PROMPT_CREATION_RULES` defined in the same file. It prepares visual
prompts and uses available image tools to request generation or editing through
ComfyUI. Its preset enables Image Generation as a default feature and explicitly
allows Open WebUI's built-in image-generation tool, with native function calling.
The managed system prompt requests exactly one image-tool call unless the user
specifies a larger count and forbids retries or extra variants after success.
Existing chats may still need
the Image toggle enabled in the message input's Integrations menu; the default
feature applies to new chats. The system prompt does not add tool access by itself.
For video requests, Image Generation writes a prompt for one continuous action with
a clear pace and camera direction. For a starting image, it describes changes from
the first frame. A prompt-only request returns the text. To render the clip, select
**+ → Video** and the desired connection. On upgrade, the preset receives the video
guidance once, preserving custom prompt text and existing tool preferences.
Creativ receives the English `CREATIV_SYSTEM_PROMPT` for
creative writing, including stories, lyrics, advertising copy, birthday wishes,
and personal messages. It follows the user's language, audience, tone, and format.
Allround receives the English `ALLROUND_SYSTEM_PROMPT` for concise answers and
focused web research, prioritizing factual accuracy, primary sources, citations,
and explicit uncertainty. It requires verification of current or uncertain claims
when search tools are available and discloses when verification is unavailable.
The prompt does not enable web search by itself; enable it in Open WebUI as
described in the web-search setup above. The Allround preset enables Web Search
as a default feature, its model capability and builtin tool category, and native
function calling. The global search setting and the user's feature permission
must still allow web search.
ComfyUI renders the actual images.

The presets use separate IDs: `ai-stack-coding`, `ai-stack-allround`,
`ai-stack-creativ`, and `ai-stack-image-generation`. Each references its upstream
model via `base_model_id`. Original models remain selectable with their original
names and default settings. Missing base-model entries are registered with empty
parameters so regular users can access them; existing base-model entries are
preserved. All four presets and their two base models receive public read grants
(`user:*`, `read`). Existing grants are retained; no new write or anonymous access
is granted. Users must still have an approved account and the applicable feature
permissions for web search or image generation.

Existing installations migrate the managed chat presets automatically on the
next Open WebUI startup. The one-time marker
`ai_stack.model_presets.big_chat_v1` tracks this change. The migration preserves
custom names, prompts, sampling settings and existing grants; it verifies read
access to the shared base model before recording completion. Downloads now
prefetch the shared chat model, Small and the ComfyUI assets.
Previously cached model files are not automatically deleted.

The script updates only presets bearing its management marker and refuses to
replace unrelated models with colliding IDs. It does not remove legacy database
entries. If an older name-override script was already applied to the live database,
reset those base-model names and parameters in Open WebUI separately; creating
these additional presets does not undo earlier database changes.

To explicitly reapply the managed defaults later, run from the stack directory
on the GPU host after an admin exists:

```bash
sudo docker compose exec -T openwebui python - < /path/to/ai-stack/config/openwebui/apply_openwebui_parameters.py
sudo docker compose restart openwebui
```

Refresh the browser afterwards. The script uses Open WebUI's model store and
persists the names and system prompts in its database. Rerunning clears sampling
overrides and reapplies all four presets' system prompts. Existing installations that have already
completed initialization must run this command to apply the updated system prompts.
Unrelated model parameters, metadata, ownership, activation state and existing
access settings are preserved; the public read grants are added if missing. Edit `ROLE_PARAMS` in the script to change the managed defaults.
Account or chat sampling overrides can take precedence over these model defaults;
clear such overrides when testing the presets.
See [Open WebUI parameter precedence](https://docs.openwebui.com/features/chat-conversations/chat-features/chat-params/).
Model IDs and existing chat references remain unchanged. A fresh Open WebUI
database is initialized automatically after signup. The manual restart clears cached model lists.

ComfyUI's native workflow browser and Open WebUI use different JSON formats.
Open WebUI submits its existing API graph with every generation/edit request;
it does not need a saved workflow in ComfyUI's user folder. Native editor
workflows are now also included in `config/comfyui/workflows`:

- `unsloth_qwen_image_2_1.json`: text-to-image generation.
- `unsloth_qwen_image_2_1_edit.json`: editing with two uploaded references.

Compose mounts this directory read-only at
`/opt/ComfyUI/user/default/workflows/ai-stack`, inside the persisted user tree.
Open **Workflows → ai-stack** in ComfyUI, or use **File → Open** to import one of
these JSON files. Use **Save As** outside the managed folder to retain an editable
copy. Existing user workflows are preserved.

For editing, upload your own images in both reference nodes before running;
`reference-1.png` and `reference-2.png` are placeholders. Both references feed
`TextEncodeQwenImage21`; the first determines the output canvas. The workflows
use the same Unsloth FP8 transformer, Qwen3-VL FP8 encoder and Qwen Image 2.1 VAE
as the installer. Both use Euler/simple sampling, 40 steps and CFG 1. Generation
starts at 1024x1024; editing preserves the first reference's aspect ratio at about
one megapixel, rounded to multiples of 32.

For existing deployments, run the updated installer with `--update-files` and
refresh ComfyUI after recreation. The image build installs the Unsloth FP8
loader alongside the optional GGUF nodes.

The image workflows follow the [official Qwen Image 2.1 ComfyUI templates](https://huggingface.co/Comfy-Org/Qwen-Image-2.1)
and share the [Unsloth FP8 transformer and text/vision encoder](https://huggingface.co/unsloth/Qwen-Image-2.1-FP8).
`TextEncodeQwenImage21` creates both conditioning outputs. Editing also uses
its empty latent matched to the first reference.

| Mode | API workflow | Request mappings |
| --- | --- | --- |
| Generate | `config/openwebui/qwen-image-2.1_image.json` | `qwen-image-2.1_nodes.json` |
| Edit | `config/openwebui/qwen-image-2.1-edit_image.json` | `qwen-image-2.1-edit_nodes.json` |

`config/openwebui/start.py` loads these files before starting Open WebUI.
Generation defaults to **1024x1024**, editing to about **one megapixel** at the
reference aspect ratio. Both use **40 steps**, **Euler/simple**, **CFG 1** and
full denoising. Negative conditioning is connected but inactive at CFG 1.

| Input | Generate node/key | Edit node/key |
| --- | --- | --- |
| Model | 1 / unet_name | 1 / unet_name |
| Prompt | 6 / prompt | 6 / prompt |
| Reference image | — | 12 / image |
| Width, height | 8 / width, height | Derived from the first reference |
| Steps | 9 / steps | Fixed at 40 in node 9 |
| Seed | 9 / seed | 9 / seed |
| Batch count | 8 / batch_size | One edited image |

Open WebUI maps one uploaded reference. The native editor workflow accepts two.
For additional native references, connect image loaders to the dynamic
`images.image_N` inputs and refer to them as `<image1>`, `<image2>`, etc.
The edit adapter does not supply steps. Keep `IMAGE_EDIT_SIZE=1024x1024` for
request compatibility; actual dimensions come from node 6's `resolution=1024`
and the reference aspect ratio. Increase `resolution` to 2048 for about four
megapixels, at higher memory and runtime cost. Dimensions are rounded to multiples
of 32. `reference.png` is an upload placeholder replaced by Open WebUI.

### Model files and deployment

The installer downloads these three files through `scripts/download_models.py`:

- `diffusion_models/Qwen-Image-2.1-FP8.safetensors`
- `text_encoders/Qwen-Image-2.1-text_encoder-FP8.safetensors`
- `vae/qwen_image_2.1_vae_bf16.safetensors`

The two Unsloth files total 16.52 GB on disk. A verified copy of the existing
BF16 VAE is reused. The downloader checks sizes and SHA-256 digests, resumes
interrupted downloads and retains previous models. The FP8 encoder includes
the vision components for reference-image editing.

The bundled transformer loader applies Unsloth's per-row scales on the CPU
before passing the weights to ComfyUI in BF16. Allow about 14.2 GB for the
expanded transformer alone, plus working memory, encoder, VAE and activations.
The loader creates no converted file on disk.

For automated migration, run the updated installer with `--update-files` from
the source tree. It migrates the former bundled model names, rebuilds ComfyUI,
downloads the weights, validates both workflows and applies them to Open WebUI.
For manual migration, copy the updated Compose file, ComfyUI Dockerfile,
`.dockerignore`, `config/comfyui/` and `config/openwebui/` to the deployment.
Update the model names in the deployed `.env`. The bundled defaults are shown below.

```dotenv
IMAGE_GENERATION_MODEL=Qwen-Image-2.1-FP8.safetensors
IMAGE_SIZE=1024x1024
IMAGE_STEPS=40
ENABLE_IMAGE_EDIT=true
IMAGE_EDIT_MODEL=Qwen-Image-2.1-FP8.safetensors
IMAGE_EDIT_SIZE=1024x1024
```

Then run:

```bash
sudo docker compose --env-file .env config --quiet
sudo python3 /path/to/ai-stack/scripts/lock_images.py --root "$PWD" --prepare-builds
sudo docker compose -f docker-compose.yml -f compose.install.yml build comfyui
sudo python3 /path/to/ai-stack/scripts/download_models.py --root "$PWD"
sudo docker compose up -d --no-deps --force-recreate comfyui openwebui searxng nginx
sudo docker compose exec -T openwebui python -c 'import sys; sys.path.insert(0, "/etc/openwebui"); exec(compile(sys.stdin.read(), "<setup>", "exec"))' < /path/to/ai-stack/config/openwebui/verify_qwen_workflows.py
sudo docker compose exec -T openwebui python -c 'import sys; sys.path.insert(0, "/etc/openwebui"); exec(compile(sys.stdin.read(), "<setup>", "exec"))' < /path/to/ai-stack/config/openwebui/apply_qwen_images.py
sudo docker compose restart openwebui
```

Wait until ComfyUI and Open WebUI are healthy before running the two Python
commands. `apply_qwen_images.py` updates the generation/editing and background task settings
in the initialized Open WebUI database, using the image switches, model names,
sizes and generation steps from the container environment. It also adds the managed
API connections; chat models, users and unrelated settings are retained. It uses the current Open WebUI per-key config API. With an older
Open WebUI build, update the image or import both API workflows and mappings
under **Admin Settings → Images**, selecting ComfyUI for generation and editing.
Saved database settings override environment defaults, so apply/import this
configuration even after changing `.env`. Refresh the browser afterwards.

SearXNG and NGINX are recreated because the old Compose file incorrectly assigned
the Open WebUI wrapper to SearXNG and its config mount to NGINX. The updated file
places both under Open WebUI. For installer-managed deployments, include
`-f docker-compose.yml -f compose.install.yml` in Compose commands.

The old FLUX workflow exports are removed from this repository. After stopping
ComfyUI during the migration, these three obsolete model files and any old
workflow exports can also be removed from the deployment:

```bash
sudo rm -f -- data/comfyui/models/unet/flux2-dev-Q4_K_M.gguf \
  data/comfyui/models/text_encoders/mistral_3_small_flux2_fp4_mixed.safetensors \
  data/comfyui/models/vae/flux2-vae.safetensors \
  config/openwebui/flux2-dev_image.json config/openwebui/flux2-dev_nodes.json
```

The schema check validates installed nodes, model filenames and graph links;
it does not allocate GPU models. Verify runtime behavior with one image
creation and one edit using an uploaded reference. Inspect ComfyUI and Open
WebUI logs for model loading, missing model files or VRAM errors.

The existing Open WebUI document defaults remain hybrid retrieval, five results,
1,000-character chunks and 150-character overlap. Existing chunks require
re-indexing to change their split sizes. Use HTTPS through NGINX on port 8443;
new accounts default to `pending`.

References: [ComfyUI Qwen nodes](https://github.com/Comfy-Org/ComfyUI/blob/v0.37.0/comfy_extras/nodes_qwen.py),
[GGUF loader](https://github.com/leejet/ComfyUI-GGUF/blob/main/loader.py),
[Open WebUI image mappings](https://github.com/open-webui/open-webui/blob/main/backend/open_webui/utils/images/comfyui.py).

---

# Routine Operations

```bash
# Show status
sudo docker compose ps

# Follow all logs
sudo docker compose logs -f

# Restart one service
sudo docker compose restart llama-cpp

# Stop and remove containers while preserving bind-mounted data
sudo docker compose down

# Pull upstream images, rebuild the Open WebUI derivative and recreate services
sudo docker compose pull --ignore-pull-failures
sudo docker compose build openwebui
sudo python3 scripts/prepare_playwright.py --root "$PWD"
sudo docker compose -f docker-compose.yml -f compose.playwright.json build playwright
sudo python3 scripts/verify_playwright.py --root "$PWD"
sudo docker compose up -d
```

Rebuild the llama.cpp images explicitly when changing the backend, ROCm target or
llama.cpp revision. Back up `.env`, `config/llama-cpp/`, the TLS certificate,
and `data/` before upgrades.

---

# Troubleshooting

If Open WebUI stops responding, inspect the container before recreating it.
Use `docker stats --no-stream` for current resource use and, while the container
is running, `docker exec openwebui df -h /dev/shm` for its shared-memory usage.
Check the host kernel journal for out-of-memory kills around the incident.
`OPENWEBUI_SHM_SIZE` limits the private Open WebUI shared-memory filesystem
(default 2 GiB). To apply a changed value, recreate the Open WebUI container
with the deployment's Compose files, including its image lock.

- **`unknown or invalid runtime name: amd`:** rerun
  `sudo amd-ctk runtime configure` and restart Docker.
- **llama.cpp cannot see the GPU:** verify `rocminfo`, membership in the
  `render` and `video` groups, the AMD runtime, and the selected
  `AMD_VISIBLE_DEVICES` value.
- **ComfyUI cannot see the GPU:** check `docker compose logs comfyui`, verify
  that `HIP_VISIBLE_DEVICES` selects an available device, and run
  `docker compose exec comfyui python3 -c 'import torch; print(torch.cuda.is_available(), torch.version.hip)'`.
- **NGINX continuously restarts:** confirm `nginx.crt` and `nginx.key` exist,
  then run `docker compose logs nginx`.
- **Open WebUI receives 401 responses:** make the `.env` API key and the secret
  file identical, then recreate Open WebUI with
  `docker compose up -d --force-recreate openwebui`.
- **The first model request times out:** check `docker compose logs -f
  llama-cpp`. Run `sudo python3 /path/to/ai-stack/scripts/download_models.py --root /opt/ai-stack` after adding presets.
  Installation prefetches weights, but loading a large model into VRAM still takes time.
- **Prometheus has no llama.cpp target:** load a model first. Discovery exports
  only models whose router status is `loaded`.
- **A container cannot write its data:** reapply the ownership commands in the
  persistent-volume section.

---

# Validation Checklist

- IOMMU is enabled and every passed-through GPU function uses `vfio-pci`.
- Ubuntu boots with the GPU attached and `rocminfo` detects it.
- Docker lists the `amd` runtime.
- `.env`, the llama.cpp secret, models, and TLS files are configured.
- `docker compose exec -T llama-cpp llama-server --list-devices` lists a GPU
  for the configured backend (`ROCm`/`HIP` or `Vulkan`).
- `docker compose config --quiet` succeeds.
- All 13 Compose services are running and the gateway endpoints respond.
- ComfyUI responds through NGINX on the configured TLS port (default 8444) and reports a ROCm-enabled
  PyTorch build.
- At least one configured model can answer an authenticated chat request.
- The provisioned Grafana dashboard is available and Prometheus parses its rules.
  Missing optional speculative-decoding metrics may leave their panels empty.

## Security policy and upgrades

See [SECURITY.md](SECURITY.md) for ComfyUI password setup, the terminal access group,
CORS, existing encryption-key migration, image locking and deployment checks.
Deploy this security update with the installer and `--update-files`; copying only
the Compose file omits the generated authentication file and new secrets.
Installer/systemd startup uses `compose.image-lock.json` to retain installed image
identities. Include `-f compose.image-lock.json` after the base Compose file in
manual operational commands when using this lock.
