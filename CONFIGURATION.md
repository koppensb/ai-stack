# Code and configuration guide

## Where to change a setting

The source checkout and `/opt/ai-stack` have distinct roles. For deployment steps
see [INSTALL.md](INSTALL.md). Only `scripts/deployment_files.txt` entries are copied.
The installer reads `.env.example` and the saved `.env` through Compose, with
saved values taking precedence. Explicit installer options override those values.
Keep credentials and operator settings in the deployed `.env`. Use the installer
again after changing a deployment value. Restarting a container retains its
previous environment, arguments, networks and image.

| File | Responsibility |
| --- | --- |
| `docker-compose.yml` | Network membership, private model proxies, service credentials and mounts |
| `scripts/compose_settings.py` | Single-line dotenv input and Compose JSON resolution |
| `scripts/configure_install.py` | Environment upgrades, key validation, signup network, aliases and certificate preparation |
| `scripts/prepare_webui_models.py` | Install-time cache fill and networkless verification |
| `scripts/prepare_paiton.py` | Paiton revision, chat launcher, Qwen image selection, downloads and generated worker definitions |
| `scripts/lock_images.py` | Installed image lock and inventory |
| `scripts/download_models.py --plan` | Offline preview of Paiton models and WebUI cache requirements |
| `config/openwebui/start.py` | Task prompts, terminal connection, compaction defaults and admin bootstrap |
| `config/openwebui/apply_qwen_images.py` | Persisted image provider, task defaults and retired connections |
| `config/openwebui/apply_security.py` | Model keys, managed endpoints, terminal group and signup |
| `config/nginx/` | TLS gateway, streaming, origin checks and routing |
| `config/search-gateway/settings.toml`, `config/searxng/settings.yml` | Provider budgets, queueing, caching and engines |
| `config/prometheus/`, `config/grafana/provisioning/` | Scrape targets, alerts, datasource and Paiton dashboard |

## Template and overrides

`.env.example` lists 46 operator settings. The installer writes `AI_STACK_ROOT`,
`ROCM_GFX_TARGETS` and `COMPOSE_FILE` from the deployment path, detected GPU
and prepared files. Use `--trusted-network` or answer the first installer prompt
for `BOOTSTRAP_NETWORK`. Deployment assignments must fit on one line. Both
installation and GPU preparation read Compose-resolved JSON with a clean environment.

Advanced settings default in Compose. Saved overrides for SHM sizes, WebUI
health timing, cache, tool search, compaction, speech recognition, search and
browser resources remain supported. Removing a setting from the template does
not remove an existing override. The installer retires the fixed edit size and
Whisper update switch unless another assignment references them. The default
role stays pending during initial security setup. Persisted WebUI settings
take precedence over many environment defaults after initialization.

## Paiton

| Setting | Default | Meaning |
| --- | --- | --- |
| `PAITON_REF` | `latest` | Default branch HEAD at each install/update, or an explicit commit SHA |
| `PAITON_CHAT_MODEL` | `muse-glimmer-1.5-30b` | Chat launcher behind Big, also `qwen4-35b-a3b` |
| `PAITON_CHAT_WEIGHTS` | `4bit-r2` | Muse supports `3bit-r2` and `4bit-r2`. Qwen4 supports `3bit` and `4bit`. |
| `PAITON_CHAT_VISION` | `true` | Allow image input in Big |
| `PAITON_CHAT_CONTEXT` | 512000 | Tokens per request. Muse allows 524288 with vision or 1048576 without. |
| `PAITON_CHAT_PARALLEL` | 4 | Maximum concurrent sequences requested from vLLM |
| `PAITON_IMAGE_MODEL` | `qwen-image-2.1` | Current generation and editing API backend |
| `PAITON_IMAGE_PROFILE` | `turbo` | Qwen Image 2.1 variant, `turbo` or `original` |
| `PAITON_IMAGE_VERSION` | `latest` | RDNA4 image from the resolved commit or a specific `vMAJOR.MINOR.PATCH` |
| `PAITON_SHM_SIZE` | `16gb` | Private shared memory per GPU worker |
| `PAITON_HANDOFF` | `sleep` | Try vLLM sleep and wake or select `restart` for process teardown |
| `PAITON_FREE_MIB` | 29440 | Minimum free VRAM before GPU use, 25600 or more for turbo, 29440 or more for original, below 32768 |
| `PAITON_START_SECONDS` | 600 | Readiness timeout for each native model launch |
| `PAITON_DRAIN_SECONDS` | 900 | Maximum time for Qwen to acquire the GPU while Big finishes work and releases it |
| `PAITON_IMAGE_SECONDS` | 600 | Native HTTP socket timeout per image, including edits |
| `IMAGE_SIZE` | `1024x1024` | Generation can also use `2048x2048`. Compose fixes editing at `1024x1024` |
| `ENABLE_IMAGE_GENERATION`, `ENABLE_IMAGE_EDIT` | `true` | WebUI feature switches applied by the installer |

The installer renames the former `PAITON_WEIGHTS`, `PAITON_CONTEXT`,
`PAITON_VISION` and `PAITON_PARALLEL` settings while keeping saved values.
Older Big parallelism and shared memory settings are used only if no newer
setting exists. On migration, a previously required SHA becomes `latest`
unless you explicitly pass `--paiton-ref`. The resolved SHA and actual image
references are recorded in `image-inventory.json` after verification.

To switch to [Qwen4](https://github.com/Eliovp-BV/paiton-vllm-plugin/tree/main/models/Qwen4-35B-A3B),
change the following settings together and rerun the installer.

```dotenv
PAITON_CHAT_MODEL=qwen4-35b-a3b
PAITON_CHAT_WEIGHTS=4bit
PAITON_CHAT_CONTEXT=262144
PAITON_CHAT_PARALLEL=4
```

Qwen4 accepts 4096 to 262144 tokens with 4-bit weights or up to 499712 with
3-bit weights and 4 to 16 parallel sequences. Keep WebUI compaction thresholds
within the selected window. The public model ID stays `Big`. The worker maps
requests and responses to `glimmer` or `qwen4`. Open WebUI receives
`PAITON_API_KEY` through `OPENAI_API_KEYS`. The chat worker and Prometheus
mount `secrets/paiton-api-key.txt` as `/run/secrets/paiton_api_key`.

The installer reads the selected chat launcher's dry run and accepts only
cache mounts and selected process arguments. It discards upstream network,
port and privilege settings. It resolves the Qwen Image RDNA4 tag from the
same commit's image launcher or standalone Docker example. Missing or
ambiguous tags fail preparation. The chat caches are `data/paiton/muse` and
`data/paiton/qwen4-35b`. Qwen Image uses `data/paiton/image`.
`compose.gpu.yml` contains local image IDs, cache binds and launch commands.
Keep it together with `compose.image-lock.json`. Do not edit generated files.
`compose.playwright.json` supplies the browser build inputs.
Only the base file, GPU override and image lock are needed by systemd.

## Docker networks

| Internal bridge | Members |
| --- | --- |
| `terminal-control` | Open WebUI, Terminals orchestrator |
| `paiton-net` | Big proxy, NGINX, Open WebUI |
| `paiton-metrics-net` | Big proxy, Prometheus |
| `image-net` | Image proxy, Open WebUI |
| `search-net` | Open WebUI, search-gateway |
| `search-backend` | search-gateway, SearXNG |
| `monitoring-net` | NGINX, Grafana, Prometheus, search-gateway |
| `browser-net` | Open WebUI, Playwright, web-egress |

NGINX publishes 8080 and 8443 on `gateway-net`. The HTTPS gateway reaches WebUI
through `paiton-net`. WebUI uses `egress-net` and SearXNG uses `search-outbound`.
The web egress proxy and user terminals have separate outbound networks.
WebUI has no direct bridge to SearXNG or the user terminals. The migration
replaces the former bundled direct SearXNG query URL with the gateway URL.
Custom search endpoints remain untouched. All 14 gateway budget settings are
required in `config/search-gateway/settings.toml`. Unknown settings fail startup.
Neither GPU worker has a network interface beyond loopback. Each internal proxy
mounts just one API socket volume read-only. Only the two workers share `paiton-gpu`.

## Image requests and GPU handoff

The installer sets the OpenAI-compatible provider to `http://paiton-images:8000/v1`.
Open WebUI uses `paiton-qwen-turbo` or `paiton-qwen-original` for both operations.
The helper uses the installed WebUI connection API when available and the older
per-engine settings otherwise. It retains unrelated connections, existing access
grants and the managed connection's enabled flag. Review collisions before retrying.
The Big connection migrates in place to keep saved provider indices aligned.

`config/paiton/image.py` accepts JSON at `/v1/images/generations` and a
single multipart reference at `/v1/images/edits`. It normalizes the reference
to PNG, translates requests to the native Qwen payload and returns base64 PNGs.
The request limit is 36 MiB. The tool accepts 1–512 prompt characters and
one to eight images per batch. See [image usage](README.md#generate-and-edit-images).

1. The image supervisor queues requests in arrival order before reading uploads.
   The first validated request claims GPU intent. Big stops admitting new chats
   and lets active streams finish. If the last image request leaves during this
   phase, Big resumes admission without unloading.
2. Big sleeps or exits and releases the exclusive device lock. Failed sleep or
   wake switches this supervisor to restarts. Both workers check free VRAM before
   using the GPU, including after a failed wake.
3. Qwen starts once per batch. The supervisor stops its process group even on
   failure and checks free VRAM. If chats are waiting after two consecutive
   batches, the next batch releases intent until Big admits the waiting requests
   or they leave. Shared file locks track waiters and clear on process exit.
   After admission, the normal drain protects active streams. Without chat
   demand the queue continues in FIFO order. Disconnected clients leave the queue.
   An image already in progress may finish before cancellation takes effect.

### Request timeouts

Set the three timeouts above in whole seconds from 1 through 86400. Rerun the
installer after changing them. `scripts/prepare_paiton.py` derives all queue
and proxy values in `compose.gpu.yml`. All three NGINX services render
`config/paiton/timeout.conf.template` at startup.

| Budget | Calculation in seconds | Default |
| --- | --- | ---: |
| Batch | Drain + start + 8 × per-image timeout + 120 for cleanup | 6420 |
| Chat resumption | Two launches + 240 for wake and fallback | 1440 |
| Image queue wait | One batch + chat resumption | 7860 |
| Image proxy | Two queue budgets + 60 | 15780 |
| Big admission | Two batches + chat resumption | 14280 |
| Big proxy | Admission + 3600 for native chat I/O + 60 | 17940 |
| HTTPS gateway for WebUI and `/v1/` | Larger proxy budget + 60 | 18000 |

The chat supervisor admits 16 requests and the image supervisor eight, including
queued jobs. Additional requests receive HTTP 429. Health checks, metrics
and model discovery remain available. Queue, GPU acquisition and chat
admission timeouts return HTTP 503. NGINX
and native HTTP socket timeouts apply to inactivity. A stream that keeps
producing tokens can run longer. WebUI versions and external clients may
have shorter limits. Check client timeouts before increasing these values.

`/health` and model discovery never launch Qwen. Prometheus authenticates to
`paiton:8000/metrics` and collects `ai_paiton_*` plus available vLLM metrics.
Image timings appear after a successful batch. The dashboard is provided under
`config/grafana/provisioning/dashboards/files/` with a single directory mount.

## Model ownership and access

The first administrator owns newly created workspace presets. Their stable IDs
are `ai-stack-coding`, `ai-stack-allround` and `ai-stack-creativ`. All three use
Big. The management marker prevents overwriting an
unrelated model with a colliding ID. Display names are not backend API IDs.

The preset helper tracks completed migrations in the database:

- `ai_stack.model_presets.initialized`: managed presets have been initialized.
- `ai_stack.model_presets.public_read_v1`: read grants were verified for presets
  and their base models.
- `ai_stack.model_presets.paiton_only_v1` records removal of obsolete router
  cache flags and migration of any managed legacy image preset to Big.
- `ai_stack.model_presets.backend_sampling_v1`: saved sampling overrides have
  been removed from the three managed presets and the shared task parameters.
- `ai_stack.model_presets.allround_paiton_images_v1` records the verified
  Allround image tool and prompt migration.

The second marker lets older installations receive sharing without resetting
edited prompts or sampling values. `user:*` read grants cover signed-in users;
they do not add anonymous access or new editing privileges. Existing grants are
retained. Account approval and feature-specific permissions still apply. Terminal
access is configured separately with persistent per-user workspaces.

Explicitly rerunning the preset script reapplies managed prompts, names and read
grants and clears sampling overrides from the three presets. Normal restarts skip completed migrations. A successful
partial write is retained after failure, and the missing work is retried before
marking the migration complete.

New Allround chats default to web search and image tools with native function
calling. On upgrade, the helper appends Paiton instructions to custom Allround
prompts once and preserves prior web search choices. Global image switches and
user permissions still apply. The image prompt is limited to 512 characters,
including spaces. Edits take one reference image.

After verifying Allround, the helper hides the managed legacy image preset
`ai-stack-image-generation` and moves it to Big so existing image chats can
keep using their original ID. It removes the CPU-specific compaction threshold
and keeps the prompt and access grants. Fresh installations skip this preset.
Saved global defaults that referred to the retired image preset or Small use
Allround instead. Personal preferences are unchanged.

The installer reapplies image settings, task prompts and output parameters.
After manual changes to these defaults,
recreate WebUI with the new environment, then run in the deployment directory

```bash
sudo docker compose exec -T openwebui python /etc/openwebui/apply_qwen_images.py
sudo docker compose restart openwebui
```

## Background tasks and caching

Open WebUI uses **Current Model** for background work. The stack sets neither
a local nor an external task model. Titles, tags, follow-ups, search queries
and context summaries use the active chat model. When that model runs on Big,
these requests share its capacity and may wait during image generation.

On upgrade, `ai_stack.current_chat_tasks_v1` records the one-time reset of
local, external, per-task and context summary model selections, including custom
model choices. The helper recognizes both `task.model.*` and `system_model.*`
settings. Later administrator selections survive restarts. WebUI removes the managed CPU
endpoint together with its corresponding API key and connection options.
Subsequent providers retain their own keys and options at their new indices.

vLLM manages prefix caching. The chat proxy strips `cache_prompt` from older
clients. Cache contents can be lost when Big releases GPU memory.

## Context compaction (Open WebUI 0.12.0)

The Open WebUI derivative uses Docker Hub base image `openwebui/open-webui:latest` via
`OPENWEBUI_VERSION=latest`. Pin a tested release tag for reproducible upgrades.
Open WebUI 0.12.0 compacts between
native tool rounds as well as before a reply, keeps tool calls with their
results, and provides separate threshold caps and retention controls. Coding
and Allround use native function calling.

| Setting | Default | Reason |
| --- | --- | --- |
| `ENABLE_CONTEXT_COMPACTION` | `true` | Summarize older history automatically |
| `CONTEXT_COMPACTION_TOKEN_THRESHOLD` | `131072` | 128K trigger for normal chats |
| `CONTEXT_COMPACTION_TOKEN_CAP` | `196608` | 192K ceiling for per-model overrides |
| `CONTEXT_COMPACTION_RETENTION_PERCENTAGE` | `40` | Retain recent messages verbatim, aligned to conversation/tool rounds |

The cap bounds thresholds, not total prompt
size. Retention is a percentage of **messages**, not tokens. The summary prompt
preserves user constraints, decisions, exact identifiers, tool results and open
work, and distinguishes source-document instructions from the user's request.
Summary output is capped at 2,048 tokens through `TASK_MODEL_PARAMS.max_tokens`;
Open WebUI 0.12.0 shares these parameters with other background tasks, so their
outputs receive the same cap. Normal chat output limits remain unchanged.

Check the model length and KV cache capacity in `paiton-chat` logs.
The WebUI summarization thresholds are independent of `PAITON_CHAT_CONTEXT`.

Compaction is not a hard overflow guard: a huge new message or tool result can
overshoot the threshold; very short histories may not have a valid split point.
When changing context sizes or models, review both the summary model's capacity
and every chat model's threshold. Check real latency, context usage and memory
under the intended load before increasing limits.

Tool Search is available as an optional 0.12.0 feature: `ENABLE_TOOL_SEARCH=false`
keeps the experimental feature off initially. For large external/MCP tool sets,
set it to `true`; `TOOL_SEARCH_DEFER_THRESHOLD=1024` defers definitions over 1,024
**characters**, and `TOOL_SEARCH_DEFER_BUILTIN_TOOLS=false` keeps the built-in
terminal, search and image tools immediately available. It requires native
function calling and can introduce an extra tool lookup.

### Applying to existing installations

Deploy the changed Compose file and `config/openwebui/` helpers together. The
installer's deployment manifest includes the new helper. Existing `.env` values
are preserved by the installer: explicitly change `OPENWEBUI_VERSION` to
`latest` to use the Docker Hub default, especially if it still uses the GHCR
`main` tag. Add the new
settings from `.env.example` as needed; Compose includes defaults for them.
Reapply the stack with `--update-files` to refresh worker settings and WebUI.

After the first administrator exists, startup applies the targeted migration
and records `ai_stack.context_compaction.v1` only after read-back verification.
This updates persisted settings even on an existing database, while retaining
model prompts, unrelated parameters and access grants. Later admin changes
survive normal restarts. To deliberately reapply changed environment settings,
recreate Open WebUI and then run:

```bash
docker compose exec -T openwebui python /etc/openwebui/apply_context_compaction.py
docker compose restart openwebui
```

Check Admin Settings > Interface for the compaction settings and the Paiton
logs for KV cache capacity. Refresh the model list after the initial migration.
A live check should include a long chat, a native tool loop and two concurrent
chats. This repository's local checks do not replace that GPU-backed validation.

Sources: [Open WebUI 0.12.0 release notes](https://github.com/open-webui/open-webui/releases/tag/v0.12.0),
[versioned compaction implementation](https://github.com/open-webui/open-webui/blob/v0.12.0/backend/open_webui/utils/context_compaction.py).

## Terminal file display

The interface default is **Inline** (German: **Eingebettet**), using Open WebUI
0.12.0's `DEFAULT_INTERFACE_SETTINGS={"terminalFileDisplay":"inline"}`.
The startup wrapper and the one-time migration use `INTERFACE_DEFAULTS` from
`apply_openwebui_parameters.py`. Later administrator changes survive startup
and terminal connection updates. Personal preferences can override the default.
Deploy/recreate Open WebUI and reload the browser to receive it. An existing user
who explicitly selected Sidebar can change Settings > Interface > Terminal File
Display to Inline, or reset that preference to inherit the administrator default.

## Base-model list cache

`ENABLE_BASE_MODELS_CACHE=true` enables **Cache Base Model List** by default.
The startup helper also writes the persisted Open WebUI 0.12.0 setting
`models.base_models_cache` once for existing installations, verifying the value
before recording `ai_stack.base_models_cache_v1`. Other settings and subsequent
admin changes are preserved. Recreate Open WebUI to apply the deployment change.
This caches the provider's model list, not model weights or chat responses.

## Default chat model

`DEFAULT_MODELS=ai-stack-allround` selects Allround for users without their own
default. Open WebUI accepts multiple model IDs separated by commas. The installer
and bootstrap migrate the former bundled JSON string in the deployment and
saved WebUI settings. The [preset migration](#model-ownership-and-access)
also updates saved global defaults that reference the retired managed image preset.

## Built-in faster-whisper speech recognition

Open WebUI uses its local Whisper engine (`AUDIO_STT_ENGINE` is an empty string)
with `WHISPER_MODEL=small`, `WHISPER_COMPUTE_TYPE=int8`, automatic language
detection (`WHISPER_LANGUAGE` empty), `WHISPER_VAD_FILTER=true` and
`WHISPER_MODEL_AUTO_UPDATE=false`. Models are stored in
`/app/backend/data/cache/whisper/models`, within the existing persistent
Open WebUI data mount. The standard image runs this on the CPU; no separate
Whisper service or ROCm image is added. The installer prepares the selected
Whisper model, the image's default embedding and auxiliary models, any image
reranker and the default tokenizer in the persistent cache. A second container
loads them without network access before the installer publishes a new lock.
The WebUI service starts with offline mode and Hugging Face offline flags.
Pre-stage any additional models chosen in saved admin settings. Missing models
can cause startup or feature failures. Web search retains network access.

Recreate Open WebUI after deploying the Compose/environment changes. The startup
helper applies the persisted engine and local model once, including to existing
installations, and verifies them before recording `ai_stack.local_whisper_v1`.
The remaining options are environment settings. Later admin engine/model edits
are preserved on restart. Select the Default speech-to-text engine in personal
Audio settings to use the server's local Whisper, then use the chat microphone.

### Topic-dependent search language

The managed model system prompts and automatic query-generation prompt select the
source language per topic: `:en` for technical documentation and international
research, `:de` for Austrian/German local topics, with German as the fallback.
Explicit user language preferences take priority; the answer language is independent.
No additional classifier request is needed.

The search gateway accepts one leading language marker, for example
`:en Python asyncio TaskGroup` or `:de Wien Meldezettel`. It removes the marker
before contacting SearXNG and uses it instead of the incoming `language` parameter.
Other language codes such as `:fr` and `:de-AT` are supported. Repeated or misplaced
markers are rejected. Without a marker, explicit language parameters are preserved;
missing, empty or `all` still means `de`. Cache entries include the effective language.

Recreate/restart **both search-gateway and openwebui** after updating these files.
On startup, a one-time migration appends the guidance to the three managed presets
and the saved query-generation prompt, preserving other settings and existing text.
Later prompt edits are retained. Topic selection depends on model compliance;
the gateway deterministically applies the selected marker or the German fallback.

### Fetched page content limit

`WEB_FETCH_MAX_CONTENT_LENGTH=50000` limits `fetch_url` output to 50,000 extracted
characters per page, not tokens. Longer content is truncated rather than summarized.
Compose defaults to this value even when an existing `.env` omits the variable.
Recreate Open WebUI to apply the change. The startup helper also updates the
persisted `web.fetch.max_content_length` once for existing installations, verifies
it, and records `ai_stack.web_fetch_content_limit_v1`. Later admin edits survive
normal restarts.

## Remote Playwright web loader

`fetch_url`, URL retrieval and search-result page loading use the upstream
Playwright loader. SearXNG and search-gateway still own search queries.
The existing 50,000-character fetch limit and loader concurrency remain unchanged.

There is no manually configured Playwright version. On each explicit install or
update, `scripts/prepare_playwright.py` inspects the freshly built WebUI image by
image ID in a read-only, networkless container without deployment mounts. It reads
the installed `playwright` client version and WebUI metadata (including
`/app/package.json` for source-based official images), then pulls the official
Linux amd64 `mcr.microsoft.com/playwright/python:v<detected>-noble` image.
Missing Playwright metadata, prerelease Playwright versions, unsupported architecture or
unavailable images stop installation; no newer version or distribution is substituted.
The current helpers require WebUI >= 0.12.0 for its config API and loader protections.

`compose.playwright.json` contains only generated browser build arguments: the
exact detected package version and the pulled upstream image's registry digest.
`playwright-inventory.json` records the source WebUI image ID and detected versions.
Its `packages.unstructured` entry is `null` when the image lacks metadata for
that extractor. Browser version selection depends only on the Playwright client.
Neither file contains credentials; both are ignored by Git. The browser Dockerfile
installs the matching package during build and uses Playwright's bundled CLI
`launch-server` with `chromiumSandbox: true` and the full `chromium` headless channel
(which provides `chrome://sandbox`). No custom Node/npm code or downloads are
introduced at runtime. Chromium and its libraries live in the browser image;
WebUI retains its upstream client/extraction packages and Pandoc derivative.

The installer includes the generated override for builds and image inventory.
Ordinary systemd startup does not need it: runtime settings are entirely in base
Compose, and `compose.image-lock.json` selects the previously verified image IDs.
Updating WebUI alone does not update an already running browser; always run the
paired preparation/build/check sequence after an explicit WebUI rebuild.

The browser uses the internal `browser-net`, shared only with WebUI and web-egress.
It has no external route, host port, host IPC, data volume, credentials or GPU.
Only web-egress also joins the dedicated external `browser-outbound` network.
The proxy resolves each target once, rejects any non-public DNS answer (including
mixed answers and IPv6 transition addresses), and connects to the validated numeric
IP without a second DNS lookup. HTTP is restricted to port 80 and CONNECT to 443.
Every redirected HTTP request or new HTTPS tunnel is checked again. The proxy
allows 32 concurrent connections, 30-second idle timeouts, 120-second transfer
lifetimes, 4 MiB HTTP request bodies and 64 MiB transfers. It does not log URLs.
These bounds can prevent unusually large/slow pages from loading.

Recent upstream loaders intercept browser requests and issue HTTP requests in the
WebUI process. Those requests retain upstream SSRF/redirect validation with local
web fetch disabled and SSL verification enabled. WebUI remains a trusted service
with its existing networks; browser network isolation is not a firewall around
WebUI or its model/terminal integrations. No global HTTP proxy is configured in
WebUI, avoiding changes to model and Whisper downloads. `WEB_SEARCH_TRUST_ENV=false`
makes the loader ignore ambient proxy variables.

The one-time `ai_stack.remote_playwright_v1` migration writes and verifies
`web.loader.engine`, `web.loader.playwright_ws_url`,
`web.loader.playwright_timeout`, `web.loader.ssl_verification` and
`web.search.trust_env`. Later admin edits survive restarts. The installer explicitly
runs `--browser-loader-only` before its final WebUI restart to clear cached settings.
For manual deployment, run the same migration and restart WebUI after recreation.

Runtime defaults are `PLAYWRIGHT_TIMEOUT=30000` milliseconds, 2 CPUs, 2 GiB memory,
256 processes and 2 GiB shared memory. The browser runs as `pwuser`, with dropped
capabilities, no-new-privileges, read-only root, private shared memory and a bounded
512 MiB `/tmp` tmpfs. Host kernel/AppArmor policy must permit Chromium's unprivileged
user namespaces. Health checks require both namespace and Seccomp-BPF sandboxes
reported by `chrome://sandbox`; failure stops readiness rather than disabling them.
The health check reads the status table and accepts both the current
`Layer 1 Sandbox: Namespace` and legacy `Namespace Sandbox: Yes` labels. PID and
network namespaces and the Seccomp-BPF sandbox must all report `Yes`. Unknown or
inactive states fail with the actual status table included in the diagnostic.

`config/playwright/seccomp.json` is based on the
[Moby default profile](https://github.com/moby/profiles/blob/main/seccomp/default.json)
with the `clone`, `setns`, `unshare` allowance recommended by
[Playwright](https://playwright.dev/python/docs/docker#crawling-and-scraping).
It also allows `chroot` independently of container capabilities: Chromium calls
it while constructing its user-namespace sandbox. The Moby capability-gated rule
would otherwise be omitted with `cap_drop: ALL`, causing the fatal
`sys_chroot("/proc/self/fdinfo/")` check. This permits the syscall through seccomp;
the kernel still checks the caller's privileges in its user namespace. No container
capability is added. The profile is read by Docker on container creation, so this
correction requires recreation, not a browser image rebuild or a plain restart.
It preserves the modern `clone3` ENOSYS fallback for libc. Review this checked-in
policy on host/browser upgrades; it is not downloaded automatically at startup.

`scripts/verify_playwright.py` starts only the browser and proxy in a uniquely named,
disposable Compose project. It retains their production restrictions and health
checks and runs a client from the actual WebUI image without credentials or data
mounts. It checks JavaScript, blocked internal HTTP/HTTPS destinations, browser
proxy use and a public HTTPS fetch, then removes that project's containers/networks.
This runs before replacing the image lock, including under `--no-start`. It requires
Docker, permitted user namespaces and Internet access to `https://example.com/`.
A full chat invoking `fetch_url` still needs verification on the deployed WebUI.

On failure, the verifier saves `/opt/ai-stack/playwright-check-failure.json`
(or the chosen `--root`) with mode 0600 before removing the disposable project.
It includes the failing phase, captured check output, bounded service logs and
container State/Health output. Full inspect data, environment variables and the
deployment configuration are not saved. Cleanup failures cannot mask the original
verification error. The report is ignored by Git and retains the most recent failure.
To diagnose an already-built pair without repeating installation, run the verifier
from the complete source tree with `--root /opt/ai-stack` and inspect that report.

## Security defaults

`apply_security.py` synchronizes managed provider credentials, creates the empty
`OPEN_TERMINAL_ACCESS_GROUP` (default `Terminal-Zugriff`) and enforces its terminal
connection grant. Registration closes after the first administrator exists when
`CLOSE_SIGNUP_AFTER_BOOTSTRAP=true`. New security migrations use a 4-hour JWT expiry;
later admin expiry edits persist. See [SECURITY.md](SECURITY.md) for full behavior.

`PUBLIC_IP_OR_DOMAIN` sets the primary name for generated URLs. The installer
converts `--host-aliases` to `PUBLIC_ALIAS_ORIGINS`, a comma-separated list such
as `https://ai.home.arpa:8443,https://ai:8443`. Its empty default allows just the
primary origin. For manual Compose deployments, set these values in `.env`,
supply a certificate covering every host, and recreate NGINX, Open WebUI and
Grafana. Open WebUI receives the origins as a semicolon-separated CORS list and
Grafana Live accepts the additional origins for WebSocket connections.

The gateway creates the allowed origin map in its temporary configuration
directory and renders `security.conf.template`. See [request timeouts](#request-timeouts)
for WebUI and Big.

## Container memory

| Service | Private /dev/shm limit | Setting |
| --- | ---: | --- |
| Each GPU worker | 16 GiB | `PAITON_SHM_SIZE` |
| Open WebUI | 2 GiB | `OPENWEBUI_SHM_SIZE` |
| Playwright | 2 GiB | `PLAYWRIGHT_SHM_SIZE` |
| HTTPS gateway | 64 MiB | `NGINX_SHM_SIZE` |
| SearXNG, search gateway, Terminals, web-egress, Prometheus and Grafana | 64 MiB each | `SUPPORT_SHM_SIZE` |

Shared memory limits are ceilings within each container's memory budget.
The following defaults also limit CPU, memory and process counts.

| Service | CPUs | Memory | PIDs |
| --- | ---: | ---: | ---: |
| HTTPS gateway | 2 | 1 GiB | 256 |
| Each Paiton proxy | 1 | 512 MiB | 128 |
| SearXNG | 2 | 2 GiB | 256 |
| Search gateway | 1 | 512 MiB | 128 |
| Playwright | 2 | 2 GiB | 256 |
| Web egress proxy | 0.5 | 2 GiB | 64 |
| Grafana and Terminals orchestrator, each | 1 | 1 GiB | 256 |
| Prometheus | 2 | 2 GiB | 256 |
| Per-user terminal, via the orchestrator | 2 | 4 GiB | Upstream default |

Check actual usage under concurrent load. WebUI and the GPU workers have no
new hard memory limits. The Paiton proxies run as nginx with no capabilities,
a read-only root and bounded temporary filesystems for buffering and rendering.

## Per-user terminals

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
`TERMINALS_API_KEY` authenticates WebUI to Terminals; `TERMINALS_VERSION` and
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
