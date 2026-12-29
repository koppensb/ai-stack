# AMD GPU Passthrough on Proxmox with Ubuntu VM and AI Stack

> This guide covers AMD GPU passthrough on Proxmox VE for an Ubuntu virtual
> machine and deployment of the Docker-based AI stack in this repository.

**Big** runs Muse Glimmer on [Paiton](https://github.com/Eliovp-BV/paiton-vllm-plugin).
**Allround** uses Big for conversation and Paiton Qwen Image 2.1 for image creation and edits.
Open WebUI uses the current chat model for background tasks. Open Terminal,
SearXNG, the search gateway, Playwright, Prometheus and Grafana remain available.

For an existing GPU host, go straight to [installation and upgrades](INSTALL.md).
See [configuration](CONFIGURATION.md) for runtime settings and [security](SECURITY.md)
for credentials, TLS and network boundaries.

## Prerequisites

- Proxmox VE host
- One Radeon AI PRO R9700 (gfx1201, 32 GiB VRAM)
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
read -r -p 'Reviewed Paiton commit: ' PAITON_REF
sudo bash /path/to/ai-stack/install_ai_stack.sh --host 192.168.1.50 --paiton-ref "$PAITON_REF" --install-gpu-driver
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

# Install the stack

Use a complete checkout outside `/opt/ai-stack`. Choose a reviewed 40-character
commit from the upstream Paiton repository that contains the Muse Glimmer launcher.
The installer runs that launcher as root. Use your own address below.

```bash
read -r -p 'Reviewed Paiton commit: ' PAITON_REF
sudo bash install_ai_stack.sh --host 192.168.1.50 --paiton turbo --paiton-ref "$PAITON_REF"
```

The installer handles Docker and the AMD Container Toolkit. The manual host setup
sections below are optional. If you have already tested Paiton with this stack,
reuse the saved profile and commit by running the following from the new checkout.

```bash
sudo bash install_ai_stack.sh --update-files
```

See [INSTALL.md](INSTALL.md) for the first migration from an installation without
a saved commit, driver preparation, backups and checks.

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

The output must list `amd`. Only `paiton-chat` and `paiton-image` require this runtime.
Stop any independent GPU tests before deployment.

# Use the stack

From the trusted network selected at installation, open `https://HOST:8443/`
and create the first administrator. A brief reload applies the security policy. Replace `HOST`
with the configured name and trust the deployed certificate. The first admin
owns the workspace presets. Approve other users and assign terminal access separately.

| Client or preset | Backend | Purpose |
| --- | --- | --- |
| Allround | Big and Qwen Image | General chat, web search, image generation and editing |
| Coding, Creativ | Big | Coding and writing |
| WebUI background tasks | Current chat model | Titles, tags, follow-ups, search queries and context summaries |
| OpenCode or other OpenAI-compatible client | Big | `https://HOST:8443/v1` with the existing model key |
| Grafana | Prometheus | `https://HOST:8443/grafana/` |

For OpenCode, use the following provider entry in your existing `opencode.json`.
Set `AI_STACK_API_KEY` in the client environment to the deployment's
`LLAMA_CPP_API_KEY`. Keep it out of the config file and shell history.

```json
{
  "provider": {
    "paiton": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Paiton",
      "options": {
        "baseURL": "https://HOST:8443/v1",
        "apiKey": "{env:AI_STACK_API_KEY}"
      },
      "models": { "Big": { "name": "Big" } }
    }
  },
  "model": "paiton/Big"
}
```

## Generate and edit images

Stay in **Allround** in Open WebUI. Ask it to “Create a watercolor of Vienna
at dawn” for one image, or “Write only a prompt for a watercolor of Vienna”
for text alone. For an edit, attach one still PNG, JPEG or WebP up to 4,194,304
pixels and specify what to change and what to keep.

Allround condenses the description into a Paiton prompt of at most 512 characters,
including spaces. This limit applies to the tool prompt, not the chat message.
The private image API supports `1024x1024` and `2048x2048` for generation,
`1024x1024` for edits and one to eight images per batch. WebUI uses the configured
sizes unless the tool exposes an override.

An image request pauses admission to Big while active replies finish. Big sleeps
or stops, Qwen loads once for the batch, then the image process exits before
the result is returned. Queued batches run in arrival order. Big resumes when the
queue empties or after two consecutive batches if chats are waiting. Background tasks using Big can wait for this handoff. The
installer derives the
[proxy and queue timeouts](CONFIGURATION.md#request-timeouts) from the configured
launch, drain and per-image limits. Clients may time out sooner. Check the logs
before resubmitting a job.

## Status and verification

```bash
cd /opt/ai-stack
sudo docker compose ps
sudo docker compose logs --tail 100 paiton-chat paiton-image openwebui
sudo docker compose exec -T nginx nginx -t
sudo docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
```

Check a streaming Big reply, a generated image, an edit of that image and a
second Big reply. During the image request look for `draining` then `media` in
`paiton-chat`, `Released Qwen Image` in `paiton-image` and finally `ready`.
The Grafana **Paiton** dashboard shows the transition and free VRAM.
A healthy image supervisor alone does not test inference.

Use `sudo systemctl stop ai-stack` and `sudo systemctl start ai-stack` for
routine operations. Boot uses the installed image lock and offline Paiton caches.
Run the installer for changes to model settings, build inputs or service definitions.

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
access through `search-outbound` and shares `search-backend` only with the
gateway. WebUI reaches the gateway through `search-net`. SearXNG has no published host port or NGINX route.
JSON responses are enabled in
`config/searxng/settings.yml`; the limiter is disabled for this internal service,
so no Valkey service is needed. Do not expose it publicly with this configuration.
Configuration and cache persist in `config/searxng/` and `data/searxng/`.
Configuration is mounted read-only. The installer assigns the cache to the image user.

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
external redirect bangs, unknown parameters and inline timeout controls return
HTTP 400. One leading language marker such as `:en` or `:de` takes precedence
over the `language` parameter. Additional or misplaced markers return HTTP 400.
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

Compose defaults to one search and two page loads per operation. Existing
`WEB_SEARCH_CONCURRENT_REQUESTS` and `WEB_LOADER_CONCURRENT_REQUESTS` overrides survive.
Run the updated installer with `--update-files` to apply the service changes.
Check saved admin settings and verify the search path from the deployment directory.

```bash
sudo docker compose config --quiet
sudo docker compose ps searxng search-gateway
sudo docker compose exec -T openwebui python -c 'import json, urllib.request; r=json.load(urllib.request.urlopen("http://search-gateway:8080/search?q=searxng&format=json", timeout=60)); assert isinstance(r.get("results"), list); print("Results:", len(r["results"])); print("Unavailable engines:", r.get("unresponsive_engines", []))'
```

Wait for SearXNG and search-gateway to become healthy before running the search check. The health
check uses `/healthz` without sending searches to upstream engines. A JSON response
with no results may indicate upstream engine blocking; inspect the reported
unavailable engines and `docker compose logs searxng`.

In existing Open WebUI installations, saved admin
settings can override environment defaults: enable **Web Search**, select
**searxng**, and replace any saved direct SearXNG or third-party gateway URL
with `http://search-gateway:8080/search?q=<query>&format=json` in
**Admin Settings → Web Search**. The installer does not overwrite custom saved
search endpoints, so this step matters for existing databases.
Enable web search in the chat as well.

References: [SearXNG container setup](https://docs.searxng.org/admin/installation-docker)
and [Open WebUI SearXNG integration](https://docs.openwebui.com/features/chat-conversations/web-search/providers/searxng/).

---

# Troubleshooting

- If Big stays in `loading`, check the selected commit, local weights, device
  visibility and free VRAM. Release competing GPU workloads. Inspect the worker logs.
- If sleep fails frequently, set `PAITON_HANDOFF=restart` in the deployed `.env`
  and rerun the installer. Compare cold-start time with your client timeout.
- If image tools are missing, check WebUI permissions, the enabled image provider
  and both feature switches. Review [the saved settings](CONFIGURATION.md).
- If the dashboard is missing, verify the installed dashboard directory and
  Prometheus target `paiton:8000`. The dashboard belongs inside the mounted
  provisioning directory. Avoid a second file mount below a read-only mount.
- If a service cannot start, inspect `sudo docker compose ps -a` and its logs.
  See [INSTALL.md](INSTALL.md) for recovery and upgrade procedures.
