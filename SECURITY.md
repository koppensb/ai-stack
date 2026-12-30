# AI Stack security policy

The stack assumes a trusted single Docker host and LAN/VPN clients. HTTPS does
not make the host safe for unrestricted Internet exposure. Docker/host administrators
remain trusted; internal service traffic uses HTTP. Managed runtime files and their
parent directories belong to root. The installer protects the certificate
directory with mode 0700. The private key remains mode 0600.

## Applying this update

Use the source installer with `--update-files`. The default `latest` policy
trusts the upstream default branch and its model images on each installer run.
The chat launcher runs only for a dry run under a transient systemd user with
a private network, private temporary storage, a read-only system and no host
Docker socket. The installer reads the Qwen Image tag as data. Both model
downloads use containers with access to the respective cache and optional HF
token. For reviewed deployments pin an explicit commit with `--paiton-ref`.
Keep the generated GPU configuration and installed image lock together.
Retain existing credentials, certificate files and databases. Keep secrets
out of shell history, logs and support requests.

## Model network access

Only the gateway publishes ports. It routes `/v1/` and `/health` to the Big
proxy. The worker checks the Bearer key for inference, model discovery and
metrics. The public health endpoint carries supervisor state only. The gateway
blocks `/metrics`. Prometheus uses the protected model key on its own bridge.

The raw Paiton servers run with loopback only. Their sleep, wake and native
inference ports must stay private. Each proxy has a separate socket volume.
The private image proxy relies on its isolated network with WebUI and has no
separate API key. Keep all other services off that network. WebUI enforces
account, feature and provider permissions. Remove old external firewall or
forwarding rules for port 8444.

The installer passes the optional HF token only to Paiton download commands.
It is excluded from GPU worker environments, generated launch commands and
the image inventory. Use a scoped download token and protect the root-only `.env`.

## Terminal group

`OPEN_TERMINAL_ACCESS_GROUP=Terminal-Zugriff` creates a managed group with no
members. Add only trusted users in Admin Settings → Groups. Each receives a separate persistent terminal container
and can execute commands. The Terminals orchestrator has host-level Docker socket
access; user containers do not. Administrators
retain the upstream administrative bypass. Do not change that bypass without
checking the desired admin/group behavior.

On startup, the managed connection's grants are replaced by that group's read
grant; the former user wildcard is removed. Custom connection options and an
intentional disable are preserved. Unrelated connections are untouched. A name
collision with an unmanaged group stops this migration instead of silently granting
access to existing members. Choose a different group name in that case.

## Registration and session lifetime

Set `BOOTSTRAP_NETWORK` to the smallest trusted IPv4 or IPv6 CIDR. A single
workstation can use /32 or /128. The first client to create an account becomes
administrator. Before that, NGINX permits WebUI access only from that CIDR.
It uses the immediate peer address. Do not trust a shared proxy or NAT address
that represents untrusted clients. Verify the observed source network on the host.

On every launch, the WebUI wrapper clears access markers before starting the
server. NGINX mounts their dedicated volume read-only. The health check accepts
a verified first-signup state or completed security configuration. After signup
the helper closes registration by default, checks provider and terminal settings
and reloads WebUI if cached values changed. A failure keeps general WebUI access
closed. During the reload, the browser may need a refresh. The bootstrap CIDR
does not restrict Big or Grafana, and no longer restricts WebUI after setup.
`CLOSE_SIGNUP_AFTER_BOOTSTRAP=false` deliberately disables this enforcement when
an administrator wants to reopen enrollment. New users default to pending.
The security migration sets JWT expiry to 4h once; later expiry edits are retained.
Existing issued tokens may remain valid until their original expiry; this setting
is not a token-revocation operation.

## API and encryption keys

New service keys use cryptographic randomness. The installer rejects known
examples (recognized by SHA-256 fingerprints), short or excessively repetitive keys; this is a format check, not proof
of entropy. During migration the installer checks the current and previous
model key names and files and rotates the obsolete bundled example value.
Conflicting real keys stop the upgrade. The file
secret, `.env` and managed WebUI provider credentials are kept aligned. External
API clients must receive a newly rotated model key separately.

Do not rotate `WEBUI_SECRET_KEY` casually: preserve the original value for existing
Open WebUI databases. Missing originals cause the installer to stop before writing
credentials. Recover the original from the old deployment before proceeding.

`GRAFANA_SECRET_KEY` is independent of the administrator password. New installations
receive a random value. Existing SQLite installations without a configured key
are inspected read-only: automatic generation is allowed only when no encryption
material is found in the inspected stores/columns. Otherwise the installer stops.
A non-default original key must be retained in `.env`; a default/weak original key
requires a deliberate Grafana secret migration before this update. Do not insert
a fresh key merely to bypass the check: existing ciphertext will become unreadable.
The conservative check can reject a database requiring version-specific review.
It does not implement arbitrary Grafana ciphertext conversion.

For a default-key database with encrypted values, retain a consistent database and
configuration backup, inventory affected data-source/alert/plugin credentials,
and perform the migration against its exact Grafana version in maintenance mode.
Re-provision those secrets under the new key or use a supported key-provider
migration. Grafana's re-encrypt command alone does not make an unknown old key
recoverable. Never delete the database as a shortcut.

Grafana cookies explicitly use Secure and SameSite=Lax. Secret files and runtime
workspaces are excluded from Git and the Docker build context. Keep database and
configuration backups protected; Docker environment values and Compose secrets
remain accessible to authorized host administrators.

## CORS and browser policy

Open WebUI accepts the primary and explicitly configured alias HTTPS origins on
port 8443. The direct `/v1/` route enforces the same allowlist at NGINX and
supplies controlled preflight headers; wildcard upstream CORS headers are hidden. CLI/server clients without
Origin remain allowed but must authenticate with the model API key. CORS is not
an authentication mechanism.

NGINX checks the requested hostname and Host header against the configured
primary name and aliases on HTTP and HTTPS. Unknown names return 421.
The access log contains just the method and normalized URI path. Avoid putting
credentials in paths. All three proxies discard HTTP error messages because
they can include the original request and query string. Process and startup
diagnostics remain enabled. Upstream applications maintain their own logs.

NGINX replaces client-supplied X-Forwarded-For with the immediate client IP. The
current design assumes NGINX is the outermost proxy. If another trusted proxy is
added, configure and validate its real-IP trust boundary explicitly.

The HTTPS listener offers the hybrid TLS 1.3 group `X25519MLKEM768` using
the official `nginx:stable-trixie` image and Debian's OpenSSL 3.5. It combines
X25519 and ML-KEM-768 for key exchange. Certificate authentication still uses
the deployed certificate's signature algorithm. Classical TLS 1.3 groups and
the existing TLS 1.2 ECDHE cipher suites remain available.

To verify a deployed listener, run these handshakes from an OpenSSL 3.5+
client. Replace the hostname and supply your CA via `-CAfile` if needed.
Repeat for the internal name. Check the protocol and
peer key exchange group in the output.

```bash
host=ai.example.com
port=8443
for group in X25519MLKEM768 X25519; do
  openssl s_client -connect "$host:$port" -servername "$host" -verify_hostname "$host" \
    -verify_return_error -tls1_3 -groups "$group" -brief </dev/null
done
openssl s_client -connect "$host:$port" -servername "$host" -verify_hostname "$host" \
  -verify_return_error -tls1_2 -brief </dev/null
```

The enforcing CSP additionally restricts objects, base URLs and form submissions.
A stricter script/connect policy is Report-Only until browser checks cover uploads,
previews, WebSockets, Grafana and tools. Inspect browser CSP messages; no remote
report collector is configured. The stricter script policy is not yet enforced.
Microphone use is allowed for the WebUI origin only; camera/geolocation stay denied.

## Images and maintenance

After an explicit install/update, `scripts/lock_images.py` records all installed
image IDs in `compose.image-lock.json`, plus original references, available
registry digests and the selected model and resolved Paiton commit in
`image-inventory.json`. The lock also overrides `TERMINALS_IMAGE` with the
pre-pulled worker's repository digest. Neither file contains credentials. Installer runtime commands and systemd load the lock with
pulling disabled. Manual commands must also include this override to use the lock:

```bash
cd /opt/ai-stack
sudo docker compose -f docker-compose.yml -f compose.gpu.yml -f compose.image-lock.json up -d --no-build --pull never
```

Build/pull steps in a deliberate installer update use the configured source refs
and tags, then refresh the lock. The lock makes normal startup reproducible, not
source builds across future updates. Keep locked images available locally. Review
upstream releases and use an installed container scanner (for example Docker Scout
or Trivy) on the recorded images before production updates. No scan results are
claimed by this repository change.

## Deployment verification

### Remote browser isolation

Playwright runs separately as a non-root user, with Chromium's namespace/seccomp
sandbox enabled, dropped capabilities, no-new-privileges, a read-only root and
limited disposable storage/resources. Its control endpoint is reachable only on
the internal browser network; it has no host-published port or public proxy route.
Treat that endpoint as privileged browser control. Network isolation supplies its
access boundary, not an Internet-facing authentication mechanism.

The browser has no direct external route and uses the public-only web-egress proxy.
The proxy rejects private, loopback, link-local, multicast, reserved and IPv6
transition destinations and pins DNS answers to the actual connection address.
WebUI's own intercepted requests remain subject to its upstream SSRF controls;
WebUI still has its existing trusted integration/network access. These controls
do not isolate a compromised WebUI process. See the precise boundaries and limits
in [CONFIGURATION.md](CONFIGURATION.md#remote-playwright-web-loader).

The installer derives the browser version from the actual WebUI image and verifies
the pair in disposable containers before writing the image lock. Normal boot
downloads/builds nothing. Container isolation shares the host kernel; keep the
host and both application images maintained through deliberate installer updates.

Before exposing the updated services, verify on the host:

- Run `nginx -t` in all three NGINX containers and check Compose health.
- Verify a foreign Host returns 421 on both listeners. Before signup check
  WebUI from inside and outside the trusted CIDR. Confirm the latter gets 403.
  After signup verify login from both and confirm registration is closed.
- Check that no image server is published and only the WebUI service shares
  the internal image proxy network.
- `/v1/models` without/wrong API key is rejected by Paiton; a valid key works.
  A foreign browser Origin returns 403; permitted OPTIONS receives the exact origin.
- WebUI login, native tools, image generation and editing, streaming and microphone work.
- A normal user outside the terminal group cannot list/use the terminal; a group
  member can. Confirm the public grant is gone in saved Integrations settings.
- Grafana login cookies include Secure, and existing configured data sources work.
- TLS 1.0/1.1 fail, TLS 1.2/1.3 work, and the certificate is trusted, matches the
  hostname and is not near expiry. Arrange CA trust and certificate renewal on the
  host; this update does not replace or renew certificates.
- Review host firewall/NAT and recorded image vulnerabilities independently.

## Empty credential templates

Credential fields in `.env.example` and SearXNG settings are empty. Compose requires
nonempty runtime secrets; the installer generates missing values. Historical
placeholder values are recognized by non-secret fingerprints so upgrades do not
restore insecure example keys. Session/encryption keys are never blindly rotated.
Validate a configured deployment with `docker compose config --quiet`. This
uses its existing `.env`, prints no resolved credentials and starts no services.
