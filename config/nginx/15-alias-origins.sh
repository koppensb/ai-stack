#!/usr/bin/env bash
# The official entrypoint runs this before NGINX reads its maps on each start.
set -euo pipefail
export LC_ALL=C
directory=${NGINX_ENVSUBST_OUTPUT_DIR:?}
mkdir -p "$directory"
# Validate characters before generating NGINX syntax. The installer checks
# the network address and prefix. NGINX also parses the CIDR at startup.
if [[ ! "${BOOTSTRAP_NETWORK:?}" =~ ^[0-9A-Fa-f:.]+/[1-9][0-9]{0,2}$ ]]; then
    echo 'Expected a trusted IPv4 or IPv6 CIDR with a nonzero prefix.' >&2
    exit 1
fi
printf '%s trusted;\n' "$BOOTSTRAP_NETWORK" > "$directory/bootstrap.geo"
api_port=8443
origins="${PUBLIC_ORIGIN:?}${PUBLIC_ALIAS_ORIGINS:+,${PUBLIC_ALIAS_ORIGINS}}"
label='[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?'
origin_pattern="^https://($label(\.$label)*):$api_port$"
if [[ "$origins" == *, || "$origins" == *$'\n'* ]]; then
    echo 'Expected comma-separated HTTPS origins on port 8443.' >&2
    exit 1
fi
IFS=, read -ra entries <<< "$origins"
: > "$directory/api-origins.map"
: > "$directory/hosts.map"
: > "$directory/authorities.map"
while IFS= read -r origin; do
    if [[ ! "$origin" =~ $origin_pattern || ${#BASH_REMATCH[1]} -gt 253 ]]; then
        echo 'Invalid public origin. Use https://DNS-name:8443 or https://IPv4:8443.' >&2
        exit 1
    fi
    host=${BASH_REMATCH[1]}
    # Prefix keys so a short host such as "default" is never a map directive.
    printf '"host:%s" 1;\n' "$host" >> "$directory/hosts.map"
    for suffix in "" ":8080" ":8443"; do
        printf '"host:%s%s" 1;\n' "$host" "$suffix" >> "$directory/authorities.map"
    done
    printf '"https://%s:%s" 1;\n' "$host" "$api_port" >> "$directory/api-origins.map"
done < <(printf '%s\n' "${entries[@]}" | sort -fu)
