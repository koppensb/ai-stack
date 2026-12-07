#!/usr/bin/env bash
# The official entrypoint runs this before NGINX reads its maps on each start.
set -euo pipefail
export LC_ALL=C
directory=${NGINX_ENVSUBST_OUTPUT_DIR:?}
mkdir -p "$directory"
api_port=8443
comfy_port=${COMFYUI_ORIGIN##*:}
[[ "$comfy_port" =~ ^[1-9][0-9]{0,4}$ ]] && ((comfy_port <= 65535)) || {
    echo 'Invalid COMFYUI_HTTPS_PORT (expected 1..65535).' >&2
    exit 1
}
# Browsers omit the default HTTPS port from the serialized Origin.
comfy_suffix=":$comfy_port"
if [[ "$comfy_port" == 443 ]]; then comfy_suffix=; fi

origins="${PUBLIC_ORIGIN:?}${PUBLIC_ALIAS_ORIGINS:+,${PUBLIC_ALIAS_ORIGINS}}"
label='[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?'
origin_pattern="^https://($label(\.$label)*):$api_port$"
if [[ "$origins" == *, || "$origins" == *$'\n'* ]]; then
    echo 'Expected comma-separated HTTPS origins on port 8443.' >&2
    exit 1
fi
IFS=, read -ra entries <<< "$origins"
: > "$directory/api-origins.map"
: > "$directory/comfyui-origins.map"
while IFS= read -r origin; do
    if [[ ! "$origin" =~ $origin_pattern || ${#BASH_REMATCH[1]} -gt 253 ]]; then
        echo 'Invalid public origin. Use https://DNS-name:8443 or https://IPv4:8443.' >&2
        exit 1
    fi
    host=${BASH_REMATCH[1]}
    printf '"https://%s:%s" 1;\n' "$host" "$api_port" >> "$directory/api-origins.map"
    printf '"https://%s%s" 1;\n' "$host" "$comfy_suffix" >> "$directory/comfyui-origins.map"
done < <(printf '%s\n' "${entries[@]}" | sort -fu)
