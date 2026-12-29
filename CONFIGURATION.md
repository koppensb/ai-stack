# Code and configuration guide

This guide explains the files that implement the stack. Inline comments describe
local decisions; README.md covers host preparation and operations, and INSTALL.md
covers the installer. Values below describe the checked-in configuration, not a
running deployment's saved settings.

## Where to change a setting

| File or location | Responsibility | When changes take effect |
| --- | --- | --- |
| `.env.example` / deployed `.env` | Deployment paths, credentials, image references, resource limits and service options | Recreate affected containers; rebuild for build arguments |
| `docker-compose.yml` | Networks, mounts, service arguments, environment mappings and health checks | Recreate affected containers |
| `llama_cpp_rocm.dockerfile` | ROCm, Vulkan and native CPU builds of the llama.cpp server/downloader | Rebuild the affected image and recreate its service |
| `compose.llama-images.yml` | Image or build selection for each llama.cpp router | Rerun the installer to prepare the selected images, refresh their locks and recreate the routers |
| `comfyui_rocm.dockerfile` | Latest stable ComfyUI, Unsloth FP8 loader, GGUF nodes and completion-time VRAM cleanup patch | Rebuild image and recreate ComfyUI |
| `openwebui_pandoc.dockerfile` | Pandoc and ComfyUI HTTP route compatibility for Open WebUI | Rebuild image and recreate Open WebUI |
| `playwright.dockerfile`, `config/playwright/` | Remote Chromium server, launch policy, seccomp profile and sandbox health check | Derive build inputs, rebuild and recreate browser |
| `config/web-egress/proxy.py` | Public-only HTTP/HTTPS proxy for browser traffic | Recreate proxy |
| `config/llama-cpp/models.ini` | Main router model IDs, downloads, loading options and Qwen4-35B-A3B sampling defaults | Recreate the router after changing defaults; prefetch assets when changing models |
| `config/llama-cpp-small/models.ini` | Small-model task router preset | Prefetch new assets, then restart/recreate that router |
| `config/openwebui/apply_openwebui_parameters.py` | Global settings migrations, workspace presets, system prompts and public read grants | Pending migrations on startup; explicit rerun for preset defaults |
| Open WebUI database | Saved admin settings, workspace models, users, access grants and initialization markers | Apply the relevant helper or edit through the UI; restart to clear cached settings |
| `config/nginx/nginx.conf` | TLS listeners and proxy routes | Validate with `nginx -t`, then reload/restart NGINX |
| `config/searxng/settings.yml` | Search engine allowlist, result formats and upstream timeouts | Restart SearXNG |
| `config/search-gateway/settings.toml` | Shared provider spacing, cooldowns, cache and request budget | Restart search-gateway |
| `config/prometheus/*.yml` | Scrapes, discovery mapping and alert rules | Validate with `promtool`, then reload/restart Prometheus |
| `config/grafana/provisioning/` | Internal datasource and file-managed dashboard | Dashboard files are scanned every 30 seconds; restart for datasource/provider changes |
| `config/llama-metrics-discovery/llama_metrics_discovery.py` | Main-router metrics discovery and VRAM coordination | Restart the bind-mounted Python process |
| `ai-stack.service` | Start/stop prebuilt containers at host boot/shutdown | Reinstall changed unit and run `systemctl daemon-reload` |

Ordinary Compose commands allow exported shell variables to override `.env`.
The installer clears the inherited environment for Compose so saved deployment
values win. `.env` is parsed by Compose, never sourced as shell code. Required
variables use `${NAME:?...}` so missing values fail validation. Only explicitly
mapped variables reach each service.

Open WebUI can retain admin settings in its database even after environment
changes. The startup wrapper supplies defaults; setup helpers perform explicit
writes to persistent configuration. Editing a system-prompt constant does not
reset presets after their initialization marker has been saved.

## Docker networks

Only NGINX publishes host ports. The service names used by NGINX, WebUI and
Prometheus stay the same across network changes.

| Internal bridge | Services |
| --- | --- |
| `frontend-net` | NGINX, Open WebUI |
| `llama-net` | Main router, NGINX, Open WebUI |
| `llama-metrics-net` | Main router, Prometheus, llama-metrics-discovery |
| `llama-small-net` | Small router, Open WebUI |
| `comfyui-net` | ComfyUI, NGINX, Open WebUI, llama-metrics-discovery |
| `search-net` | Open WebUI, search-gateway, SearXNG |
| `monitoring-net` | NGINX, Grafana, Prometheus, llama-metrics-discovery, search-gateway |
| `browser-net` | Open WebUI, Playwright, web-egress |

The separate `llama-metrics-net` keeps Prometheus off the WebUI network and
the main router off the general monitoring network. NGINX uses `gateway-net`
for its published ports. Open WebUI and SearXNG share
`egress-net`. Each router has its own Internet connection through
`llama-outbound` or `llama-small-outbound` for both installer and runtime
downloads. The routers share the writable `/models` cache. The browser proxy
and terminal services retain their separate `browser-outbound` and
`terminal-net` bridges.

When upgrading from `public-net` and `backend-net`, update any custom Compose
overrides and recreate the affected containers with the updated Compose file
and existing image lock. A restart alone keeps the old network attachments.
The network change requires no image rebuild or database migration.

## Install, update, and download helpers

- `install_ai_stack.sh` checks the host, serializes installations with a lock,
  prepares packages/runtime, copies managed files, maintains credentials, builds
  images, downloads weights, and optionally starts/verifies services. Updates
  are backed up but are not rolled back automatically on failure.
- `scripts/deployment_files.txt` is a machine-read copy allowlist: one relative
  file path per line. Do not add comments or blank lines; the installer treats
  every line as a filename. Source-only setup helpers and this guide need not
  be deployed. `apply_openwebui_parameters.py` is included because startup calls it.
- `scripts/download_models.py` reads both router INI files, handles optional MTP
  or draft assets, and runs the built `llama download` command without starting
  inference. Its `IMAGE_ASSETS` manifest supplies ComfyUI weights. Each entry pins a Hub
  revision, byte size and SHA-256 digest. The downloader verifies existing
  files and resumed downloads before reusing or publishing them. The effective
  WebUI `WAN_VIDEO=on` setting adds the pinned Unsloth FP8 weights and supporting files in `WAN_ASSETS`. Offline plans
  take an explicit `--wan-video on` to include those weights.
- `config/openwebui/start.py` loads graph/mapping JSON into environment defaults,
  serializes the terminal connection, launches the preset helper, and replaces
  itself with the upstream startup process so shutdown signals reach it.
- `config/openwebui/apply_qwen_images.py` writes the managed image workflows and
  external task model into the database. API connection URLs and keys are
  parallel arrays; their indices must stay aligned. Existing unrelated endpoints
  are retained.
- `config/openwebui/wan_video.py` switches the two private Wan connections in
  `videos.connections` when `WAN_VIDEO` changes. It uses API graphs from
  `config/openwebui/wan22_*_to_video.json`. The editor graphs live in
  `config/comfyui/workflows/`. Change size, seconds, fps and connection grants in
  the WebUI admin video settings. On upgrade, the helper recognizes the bundled FP16,
  Q5_K_M and earlier FP8 graphs with their stock field mappings and installs the Unsloth FP8
  graph and corresponding mappings. The node in `config/comfyui/unsloth_wan/`
  runs both video modes locally with 50 denoising steps by default, GPU-resident
  models, tiled VAE decoding and
  H.264 VAAPI export. The ComfyUI service passes the configured `WAN_VAAPI_DEVICE`
  to FFmpeg. Changing this setting requires container recreation.
  A connection using its former default size receives 1280x704. Edited graphs
  and custom connection sizes are retained.
  Ordinary restarts preserve those edits. Turning
  Wan off disables its connections and retains other providers. Turning it back on
  restores their previous individual enable flags. First-time setup requires
  distinct managed IDs `ai-stack-wan22-text` and `ai-stack-wan22-image`.
- `config/openwebui/apply_open_terminal.py` merges by connection ID or URL. It
  updates credentials and restricts the managed connection to the explicit terminal
  group, retaining unrelated connections, other options and an intentional disable.
- `config/openwebui/verify_qwen_workflows.py` compares API graph inputs and links
  with ComfyUI's `/api/object_info`. It checks model availability but does not run
  generation or prove that weights fit into GPU memory.


## Model ownership and access

The first administrator owns newly created workspace presets. Their stable IDs
are `ai-stack-coding`, `ai-stack-allround`, `ai-stack-creativ`, and
`ai-stack-image-generation`. The management marker prevents overwriting an
unrelated model with a colliding ID. Display names are not backend API IDs.

The preset helper tracks completed migrations in the database:

- `ai_stack.model_presets.initialized`: managed presets have been initialized.
- `ai_stack.model_presets.public_read_v1`: read grants were verified for presets
  and their base models.
- `ai_stack.model_presets.prompt_cache_v1`: cache-only migration has been verified.
- `ai_stack.model_presets.backend_sampling_v1`: saved sampling overrides have
  been removed from the four managed presets and the shared task parameters.

The second marker lets older installations receive sharing without resetting
edited prompts or sampling values. `user:*` read grants cover signed-in users;
they do not add anonymous access or new editing privileges. Existing grants are
retained. Account approval and feature-specific permissions still apply. Terminal
access is configured separately with persistent per-user workspaces.

Explicitly rerunning the preset script reapplies managed prompts, names and read
grants and clears sampling overrides from the four presets. Normal restarts skip completed migrations. A successful
partial write is retained after failure, and the missing work is retried before
marking the migration complete.

## Workflow JSON: two distinct formats

JSON does not support comments. Keep executable graphs and mapping arrays valid
JSON; use this guide and the existing editor Note nodes for explanations.

### ComfyUI API paths

Keep the managed image and Wan connection URLs at `http://comfyui:8188`.
The Open WebUI image build adds `/api` to unprefixed ComfyUI HTTP requests
for this server, including `/api/prompt`, `/api/history` and `/api/view`.
WebSockets still use `/ws` and uploads already using `/api/upload/image`
keep their path. The build stops if it cannot identify the adapter's prompt,
history or view URLs. Review the upstream adapter before updating the patch.

The coordinator calls `/api/queue`, `/api/free` and `/api/system_stats`.
The ComfyUI health check also uses `/api/system_stats`. For an installer-managed
upgrade, run `sudo bash install_ai_stack.sh --update-files` from the updated
source tree to rebuild both images, refresh the image lock and recreate the
services with the updated helpers. No URL migration or `.env` change is required.

### Open WebUI API graphs

`config/openwebui/qwen-image-2.1_image.json` and
`config/openwebui/qwen-image-2.1-edit_image.json` map node IDs to `class_type`
and named `inputs`. A link such as `["9", 0]` means output index 0 of node 9.
Node IDs are local to that graph; request mappings refer only to the API graphs.

| Nodes | Role |
| --- | --- |
| 1, 2, 3 | Load the Unsloth FP8 transformer, Qwen3-VL FP8 encoder, and BF16 VAE respectively |
| 6 | `TextEncodeQwenImage21`: positive/negative conditioning and reference-sized empty latent |
| 8 (generation only) | Allocate an empty output latent |
| 9 | Sample with 40 steps, CFG 1, Euler/simple, and denoise 1.0 |
| 10, 11 | Decode and save the result |
| 12 (editing only) | Load the uploaded reference |

The `*_nodes.json` mappings insert model filenames into node 1's `unet_name`,
prompts into node 6's `prompt`, and seeds into node 9's `seed`. Generation also
maps steps to node 9 and width, height and batch size to node 8. Editing maps the
uploaded image into node 12's `image`; its 40 steps remain fixed in the graph.

The edit encoder takes `images.image_1`, preserves the reference aspect ratio,
and resizes to roughly `resolution * resolution` pixels, rounded to multiples
of 32. `resolution=1024` yields about one megapixel. Its third output is the
empty sampling latent with matching dimensions. `IMAGE_EDIT_SIZE` is required
by Open WebUI but does not determine output dimensions. Extra uploads are not
automatically mapped. The verifier understands the encoder's dynamic image inputs.

Both paths share the same three files from the download manifest.
`config/comfyui/unsloth_qwen_image.py` applies the transformer's per-row FP8
scales on the CPU and passes BF16 weights to ComfyUI. The native Qwen
`CLIPLoader` loads the FP8 text/vision encoder. Rebuild the ComfyUI image
when updating the bundled loader.

### Native ComfyUI editor workflows

`config/comfyui/workflows/unsloth_qwen_image_2_1.json` and
`unsloth_qwen_image_2_1_edit.json` contain editor nodes, links and widget values.
They are mounted read-only in the `ai-stack` workflow folder. Use Save As elsewhere
for personal edits. They do not replace Open WebUI's API graphs.

Generation starts at 1024x1024. Native editing requires two uploaded references;
both feed `TextEncodeQwenImage21`, while the first determines the output canvas.
The same 1024-pixel resolution budget and sampling settings apply as in the API
workflow. Seed widgets randomize by default; retain a seed for comparisons.

### Grafana dashboard JSON

Compose mounts the provider file `dashboards.yml` and the dashboard JSON
directory separately, both read-only. Grafana scans `files/stack/` for the
standard dashboards and, when enabled, `files/paiton.json` for Paiton.
These are sibling mounts so Docker can create either mountpoint without
writing into the other bind. Mount any additional provider YAML files
explicitly. Recreate Grafana after changing the mounts. The existing
`compose.gpu.yml` and image lock remain compatible with this layout.

Grafana provisions [pecastro’s llama.cpp Monitoring dashboard](https://github.com/pecastro/grafana-dashboards/blob/1ef8b9424a37bcb69f82a48eb87d789e3c4a3678/prometheus/llamacpp-monitoring.json)
from `config/grafana/provisioning/dashboards/files/llamacpp-monitoring.json` with UID `llamacpp-monitoring`. The JSON is adapted from the linked revision
and uses its Prometheus datasource variable. Prometheus discovers loaded models
on the main router. Panels may be empty when no models are loaded. Some upstream
overview queries use unqualified `on()` vector matching and can fail when
multiple models are scraped at once.

The dashboard refreshes every 2 seconds, matching the Prometheus scrape interval.
The live generation stat sums `ai_llama_slot_generation_tokens_per_second`;
the generation chart shows each model/slot separately. The coordinator reuses its
authenticated `/slots?model=...&autoload=false` activity checks for every loaded
main-router model, normally every `VRAM_CHECK_INTERVAL=1` second. It computes
the increase in `next_token.n_decoded` divided by monotonic elapsed time, only
while the slot retains the same `id_task`. This measures ongoing generation,
not the lifetime-average throughput of a completed request. The log's `tg_3s`
uses a different window, so its values need not match exactly.

Idle slots report zero. A new task, a counter reset, or missing token fields
produces an unavailable sample until a valid interval exists. Failed slot reads
remove that model's live series; samples older than `max(10 seconds, 5 *
VRAM_CHECK_INTERVAL)` become NaN. No model loaded means no live series. Prompt
text, generated text and task IDs are never exported. Requests that start and
finish between polls can be missed; retain the native counters for accounting.
Only the main router is included, not `llama-cpp-small`. Polling and scrape/render
timing introduce a few seconds of delay, so this is not instantaneous telemetry.

To deploy live generation tracking without rebuilding inference images, copy the updated
coordinator Python file and dashboard JSON to their matching paths under
`/opt/ai-stack/config`, then run `sudo docker compose restart
llama-metrics-discovery` from `/opt/ai-stack`. Grafana rereads the provisioned JSON
within 30 seconds; reload the browser dashboard and select the 2-second refresh
if its URL still overrides the interval. No image-lock change is needed.

Under **Performance**, the two **Big · MTP Mean Length** panels use the same
definition as llama.cpp's `mean len` log entry. Each verification step yields one
base token plus any accepted draft tokens. The panels divide the rate of
`llamacpp:spec_decode_num_accepted_tokens_total` by the rate of
`llamacpp:spec_decode_num_drafts_total` and add one. This weights requests by
their verification steps and includes only `llama_model_id="Big"` on the main router.

The stat covers the last minute. The chart uses `$__rate_interval` with a
15-second minimum step, giving a window of at least one minute that grows when
you zoom out. llama.cpp updates these counters when requests finish. If no
verification steps were reported in the window or the build lacks either counter,
the panels show no data. With both counters available, deploying only the updated
dashboard JSON is sufficient. Grafana picks it up within 30 seconds without a restart.

On an existing deployment, `--update-files` moves the retired dashboard file
to the installer backup outside the provider directory. Grafana deletes the
old provisioned dashboard when the file is removed.

## VRAM coordination boundaries

The coordinator samples memory in MiB despite historical `_MB` option names.
Pressure is triggered by either enabled threshold: insufficient free memory or
excessive used percentage. Recovery requires both enabled criteria to clear their
hysteresis margins. In automatic probe mode the last working source is tried
first; a specific source disables fallback. GPU indices can differ by API/device
visibility and must identify the intended physical GPU.

Busy image work can trigger unloading of one verified-idle main-router model per
iteration. Idle ComfyUI can receive cache-release or full-unload requests for
llama.cpp demand. Queue/API failures are treated as unknown, not idle. Cooldowns
limit repeated attempts, including failed requests. These checks are polling:
a new request can arrive between the idle check and unload operation.

ComfyUI's `/api/free` acknowledges a request before the worker performs cleanup. The
bundled Dockerfile additionally patches the worker to release memory before
publishing completion, preserving history and status. That patch is guarded and
fails the build if the upstream anchor changes. Neither mechanism guarantees that
simultaneous requests or oversized model contexts fit the available GPU memory.

The coordinator's `/health` measures loop freshness; `/metrics` separately exposes
router reachability. `/targets.json` lists only loaded models. Prometheus injects
`autoload=false` so metric collection cannot load weights on its own.

## Current wiring to keep in mind

These are observations of the current settings, not changes made by the comment
review:

- The main router and Big preset leave context sizing to llama.cpp at model load.
- `LLAMA_CPP_MODELS_MAX` limits the number of models loaded on the main router
  (default 1). Recreate `llama-cpp` after changing it.
- `LLAMA_CPP_IMAGE_SOURCE` selects the local build (default) or `rdna-boosts`.
  The published RDNA Boosts image uses ROCm for Big and GPU-mode Small. CPU-mode
  Small uses the native local build. Use `--llama-image` to change the selection.
- For local builds, `LLAMA_CPP_BACKEND` selects `rocm` (default)
  or `vulkan` for Big and GPU-mode Small. The Vulkan image includes the Mesa
  Radeon driver. Use the installer's `--llama-backend` option to switch,
  rebuild, refresh the image lock and recreate the services.
- Local router images build from upstream llama.cpp at `LLAMA_CPP_REF`.
- `LLAMA_CPP_GPU_LAYERS` and `LLAMA_CPP_BATCH_SIZE` control GPU offloading and
  logical prompt batch size only for Small in GPU mode. This profile uses a
  q8_0 KV cache and Flash Attention.
- `LLAMA_CPP_SMALL_DEVICE=cpu` builds a ROCm-free llama.cpp image with native CPU
  instructions and OpenBLAS. It disables GPU offloading and uses a q8_0 cache
  for both keys and values with Flash Attention enabled. This reduces KV cache
  memory at the configured context length. `LLAMA_CPP_SMALL_CPU_BATCH_SIZE`
  (default 1024) controls the logical batch size for CPU prompt processing.
- `LLAMA_CPP_SMALL_UBATCH_SIZE` controls Small's physical prompt
  microbatch in both CPU and GPU modes (default 1024). The installer upgrades
  Small's previous batch and microbatch defaults of 512 to 1024, preserving other
  saved values. Keep Small's microbatch within its logical batch size.
- `LLAMA_CPP_SMALL_THREADS` controls both generation and prompt-processing CPU
  threads. `LLAMA_CPP_SMALL_CTX_SIZE` sets the context size for both profiles.
  Recreate `llama-cpp-small` to apply tuning changes. For device changes, rerun
  the installer to build and lock the matching image. The coordinator monitors
  the main router only.
- All chat workspace presets use `Big`. Existing managed chat presets
  migrate once at startup, tracked by `ai_stack.model_presets.big_chat_v1`,
  preserving custom prompts and settings.
- The current chat model supplies the native image tool's prompt. The Image
  Generation preset uses Small when selected. The external task model remains
  Small for background tasks. The `ai_stack.native_image_prompts_v1` migration
  retires the legacy image rewrite setting and the old bundled task template.

## Repository housekeeping

`.dockerignore` permits only the two Dockerfiles into build contexts because
sources are fetched during builds. `.gitignore` excludes credentials, caches,
backups and persistent service data. Empty `data/**/.gitkeep` files preserve
folders; they are not service configuration (the `data/loki` placeholder does
not mean Loki is deployed). `config/nginx/certs/placecertshere` documents the
required certificate pair and is not read by NGINX. Generated credentials,
certificates and runtime databases should not receive source-code comments.

## Prompt cache configuration

Both llama.cpp services pass `--cache-prompt`. Each managed Open WebUI preset
stores `custom_params.cache_prompt=true` as a boolean. The cache migration merges
this key without replacing unrelated custom parameters or edited system prompts;
it removes any conflicting top-level copy. Persistence is verified before saving
the migration marker. The startup helper skips a completed migration, while an
explicit preset reapply restores caching along with the other managed defaults.

The cache belongs to a resident model process and is lost on unload or restart.
It does not make answers deterministic or replace source verification. Stable
system prompts improve prefix reuse; dynamically rewritten context may reduce
it. See README.md for deployment and live verification steps.

## Context compaction (Open WebUI 0.12.0)

The Open WebUI derivative uses Docker Hub base image `openwebui/open-webui:latest` via
`OPENWEBUI_VERSION=latest`. Pin a tested release tag for reproducible upgrades.
Open WebUI 0.12.0 compacts between
native tool rounds as well as before a reply, keeps tool calls with their
results, and provides separate threshold caps and retention controls. Coding,
Allround and Image Generation already use native function calling.

| Setting | Default | Reason |
| --- | --- | --- |
| `ENABLE_CONTEXT_COMPACTION` | `true` | Summarize older history automatically |
| `CONTEXT_COMPACTION_MODEL` | `Big` | Use the main model to summarize long histories |
| `CONTEXT_COMPACTION_TOKEN_THRESHOLD` | `131072` | 128K trigger for normal chats |
| `CONTEXT_COMPACTION_TOKEN_CAP` | `196608` | 192K ceiling for per-model overrides |
| `CONTEXT_COMPACTION_RETENTION_PERCENTAGE` | `40` | Retain recent messages verbatim, aligned to conversation/tool rounds |
| `OPENWEBUI_SMALL_COMPACTION_THRESHOLD` | `24576` | Earlier trigger for the `Small` base model and Image Generation preset |

The small-model threshold is a stack setting written to Open WebUI's model
parameter `compact_token_threshold`. The cap bounds thresholds, not total prompt
size. Retention is a percentage of **messages**, not tokens. The summary prompt
preserves user constraints, decisions, exact identifiers, tool results and open
work, and distinguishes source-document instructions from the user's request.
Summary output is capped at 2,048 tokens through `TASK_MODEL_PARAMS.max_tokens`;
Open WebUI 0.12.0 shares these parameters with other background tasks, so their
outputs receive the same cap. Normal chat output limits remain unchanged.

Big's parallel slots share the unified KV cache. To assess headroom for
concurrent chats and summarization, check the context size reported by
llama.cpp after Big loads. Open WebUI's thresholds control when it summarizes
a chat independently of llama.cpp's context allocation.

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
Recreate both `llama-cpp` and `openwebui` to apply command/environment changes:

```bash
docker compose build openwebui
docker compose up -d --force-recreate llama-cpp openwebui
docker compose logs openwebui | tail -n 80
```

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

Check Admin Settings > Interface for the compaction settings, the Small/Image
Generation advanced parameters for the configured threshold, and the llama.cpp logs
for unified KV configuration. Refresh the model list after the initial migration.
A live check should include a long chat, a native tool loop and two concurrent
chats. This repository's local checks do not replace that GPU-backed validation.

Sources: [Open WebUI 0.12.0 release notes](https://github.com/open-webui/open-webui/releases/tag/v0.12.0),
[versioned compaction implementation](https://github.com/open-webui/open-webui/blob/v0.12.0/backend/open_webui/utils/context_compaction.py),
[versioned configuration keys](https://github.com/open-webui/open-webui/blob/v0.12.0/backend/open_webui/config.py),
[llama.cpp server options](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md).

## Terminal file display

The interface default is **Inline** (German: **Eingebettet**), using Open WebUI
0.12.0's `DEFAULT_INTERFACE_SETTINGS={"terminalFileDisplay":"inline"}`.
The startup helper migrates the saved `ui.default_interface_settings` once,
preserving other interface defaults; explicitly reapplying `apply_open_terminal.py`
also restores this value. Personal interface preferences can override the default.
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
saved WebUI settings. Custom model selections are preserved.

## Built-in faster-whisper speech recognition

Open WebUI uses its local Whisper engine (`AUDIO_STT_ENGINE` is an empty string)
with `WHISPER_MODEL=small`, `WHISPER_COMPUTE_TYPE=int8`, automatic language
detection (`WHISPER_LANGUAGE` empty), `WHISPER_VAD_FILTER=true` and
`WHISPER_MODEL_AUTO_UPDATE=true`. Models are stored in
`/app/backend/data/cache/whisper/models`, within the existing persistent
Open WebUI data mount. The standard image runs this on the CPU; no separate
Whisper service or ROCm image is added. Downloads/updates require network access
unless Open WebUI's offline mode suppresses them.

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
On startup, a one-time migration appends the guidance to the four managed presets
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

Each Compose service has a private `/dev/shm`. The two llama.cpp routers and
ComfyUI default to 16 GiB each. All ten other services default to 2 GiB each.
NGINX, Open WebUI and Playwright have dedicated `*_SHM_SIZE` settings. The
remaining seven services use `SUPPORT_SHM_SIZE`. The installer migrates the
former bundled values `OPENWEBUI_SHM_SIZE=256m` and `PLAYWRIGHT_SHM_SIZE=512m`
to `2g`. For manual upgrades, edit those entries in the deployment `.env`.
Recreate affected containers to apply the settings.

Each of the ten supporting services has a separate 2 GiB soft RAM reservation.
Playwright and web-egress also have a 2 GiB total memory limit by default.
Shared-memory usage counts toward the container's memory budget. Size the host
for concurrent workloads. User terminal workers are created by the Terminals
orchestrator and use their own container settings.

The NGINX entrypoint writes exact origin maps for the main and ComfyUI ports
into its temporary configuration directory. It renders `security.conf.template`
and `openwebui-timeout.conf.template` there. Only `VIDEO_GENERATION_TIMEOUT` is
substituted. This sets Open WebUI's
video deadline in seconds (default 3600). The Open WebUI proxy read timeout
includes an extra 60 seconds. ComfyUI uses
a bcrypt password file generated by the installer. The certificate-directory
permissions are intentionally unchanged.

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

## Paiton profile

The [installer](INSTALL.md#optional-paiton-on-one-r9700) saves explicit profile
and revision choices over deployment values and then template defaults.
`scripts/prepare_paiton.py` generates `compose.gpu.yml` for every profile,
including an empty service override for `off`. Rerun the installer after changes
to rebuild ComfyUI's guarded worker, regenerate the override and image lock,
recreate containers and synchronize saved image workflows. A restart alone
cannot switch profiles. Keep the generated override with its matching lock.

| Setting | Default | Meaning |
| --- | --- | --- |
| `PAITON_PROFILE` | `off` | Choose off, chat, turbo or original |
| `PAITON_REF` | empty | Required upstream launcher commit when enabled |
| `PAITON_WEIGHTS` | `4bit-r2` | Muse weights, also accepts `3bit-r2` |
| `PAITON_CONTEXT` | 512000 | Requested tokens per sequence, maximum 524288 with Vision, 1048576 without |
| `PAITON_VISION` | `true` | Allow image input to Big |
| `LLAMA_CPP_PARALLEL` | 4 | Passed to Muse as `--max-num-seqs` |
| `PAITON_HANDOFF` | `sleep` | Attempt vLLM level 1 sleep, or choose `restart` |
| `PAITON_FREE_MIB` | 29440 | Minimum free VRAM for handoff, measured through Linux DRM |

The internal `llama-cpp:8000` proxy keeps the original provider URL and key.
The supervisor maps Big to glimmer for Chat Completions, Completions and
Responses requests. Actual features depend on the packaged server. The
llama.cpp management API and GGUF INI sampling settings do not apply.
The discovery service keeps idle ComfyUI cleanup and the authenticated
Prometheus target. The separate Paiton dashboard includes scheduler and
last successful image batch timings. Native vLLM series appear only while
Big is ready. Draft counters depend on the packaged exporter.

The patched ComfyUI worker reserves the GPU for the full execution and cleanup
of one workflow at a time, including Wan and editor jobs. File locks on the
shared local volume give pending media priority over new chats. Active streams
finish first. A chat waits up to 540 seconds for admission and a workflow
waits up to 1800 seconds for Big. A caller can time out sooner. The scheduler
checks the sleep state and free VRAM, and falls back to a restart on unsupported
flags, failed sleep or insufficient release. Sleep discards the KV cache.
A failed wake also triggers a cold start. A restart can take minutes.

The `turbo` and `original` profiles use the private `AIStackPaitonImage` node
through the existing ComfyUI image adapter. WebUI uploads still use LoadImage.
The node sends a base64 PNG to the image worker. Generation supports 1024 or
2048 square pixels and a batch of 1–8 images. Editing accepts one reference
up to 4194304 pixels and returns 1024 square pixels. Prompts are limited to
512 characters. Sampling steps are fixed by the selected checkpoint. Negative
prompts and preservation of the source aspect ratio require the original
ComfyUI workflows. Each batch shares one process. Separate jobs reload Qwen.
The worker stops the process group and checks VRAM on success and failure.
A client cancellation may still wait for the in-flight render to finish.
