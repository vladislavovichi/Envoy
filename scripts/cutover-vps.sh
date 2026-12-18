#!/usr/bin/env bash

prepare_cutover() {
    local installed_version expected binary
    : "${ENVOY_CADDY_CONFIG:=/etc/caddy/Caddyfile}"
    upstream_file=${ENVOY_CADDY_UPSTREAM:-/etc/caddy/envoy/upstream.caddy}
    envoy_bin="$(uv tool dir --bin)/envoy"
    envoy_python="$(uv tool dir)/envoy/bin/python"
    for binary in pg_dump caddy curl; do
        if ! command -v "$binary" >/dev/null; then
            echo "Install $binary on the VPS." >&2
            exit 1
        fi
    done
    for file in "$ENVOY_KUBE_CONFIG" "$ENVOY_KUBE_SECRETS" "$ENVOY_CADDY_CONFIG" "$upstream_file"; do
        if [[ ! -s $file ]]; then
            echo "Configure $file before starting the Kubernetes cutover." >&2
            exit 1
        fi
    done
    installed_version=v$("$envoy_bin" --version)
    expected=$(printf '%s\n' "$tag" "$installed_version" | LC_ALL=C sort -V | tail -n 1)
    if [[ $expected != "$tag" ]]; then
        echo "The Kubernetes release $tag predates the installed release $installed_version." >&2
        exit 1
    fi
    if ! grep -Fq -- "$upstream_file" "$ENVOY_CADDY_CONFIG" || [[ ! -w $(dirname -- "$upstream_file") ]]; then
        echo "Import $upstream_file in the Envoy site, and grant the deploy user write access to its directory." >&2
        exit 1
    fi
    caddy adapt --config "$ENVOY_CADDY_CONFIG" --adapter caddyfile >/dev/null
    miniapp_url=$("$envoy_python" - "$ENVOY_KUBE_CONFIG" "$ENVOY_KUBE_SECRETS" <<'PY'
import sys
import tomllib
from pathlib import Path

from dotenv import dotenv_values
from envoy.app.settings import Settings

settings = Settings()
target = dotenv_values(sys.argv[2], interpolate=False)
for name in ("agent_key", "master_key", "bot_token", "caila_api_key"):
    value = getattr(settings, name)
    if value is None or value.get_secret_value() != target.get("ENVOY_" + name.upper()):
        sys.exit(f"The Kubernetes secrets file must preserve the existing {name}.")
config = tomllib.loads(Path(sys.argv[1]).read_text())
if not settings.miniapp_url or config.get("miniapp_url") != settings.miniapp_url:
    sys.exit("The Kubernetes TOML must preserve the current Mini App URL.")
print(settings.miniapp_url)
PY
    )
}

transfer_database() {
    local imported workload upstream temporary
    kube prepare
    upstream=$(kube expose)
    node_upstream=${upstream#Caddy upstream: }
    imported=$("${k[@]}" exec postgres-0 -- psql -XAt -U envoy -d envoy_phase0 \
        -c "SELECT EXISTS (SELECT FROM pg_namespace WHERE nspname = 'envoy_vps_cutover')")
    if [[ $imported == t ]]; then
        if [[ ! -s $state/pending ]]; then
            echo 'The Kubernetes database already contains an imported Envoy deployment.' >&2
            exit 1
        fi
        return
    fi

    workload=$("${k[@]}" get statefulset envoy --ignore-not-found -o name)
    if [[ -n $workload ]]; then
        echo 'Use a fresh namespace for the first Kubernetes cutover.' >&2
        exit 1
    fi
    if [[ $("${k[@]}" exec postgres-0 -- psql -XAt -U envoy -d envoy_phase0 -c "
        SELECT EXISTS (
            SELECT FROM pg_namespace WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'public')
                AND nspname NOT LIKE 'pg_%'
            UNION ALL
            SELECT FROM pg_class WHERE relnamespace = 'public'::regnamespace
            UNION ALL
            SELECT FROM pg_proc WHERE pronamespace = 'public'::regnamespace
        )") != f ]]; then
        echo 'The Kubernetes database must be empty before importing.' >&2
        exit 1
    fi

    "$envoy_python" "$source_dir/scripts/dump_vps_postgres.py" /dev/null --schema-only --no-sync
    record pending
    "$envoy_bin" stop bot
    temporary=$(mktemp "$state/source.XXXXXX")
    if ! "$envoy_python" "$source_dir/scripts/dump_vps_postgres.py" "$temporary"; then
        rm -f -- "$temporary"
        return 1
    fi
    mv -- "$temporary" "$state/source.backup"
    "${k[@]}" exec -i postgres-0 -- sh -ec '
        work=$(mktemp -d)
        trap '\''rm -rf -- "$work"'\'' EXIT
        cat > "$work/source.backup"
        pg_restore --no-owner --no-acl --file "$work/restore.sql" "$work/source.backup"
        printf "\nCREATE SCHEMA envoy_vps_cutover;\n" >> "$work/restore.sql"
        psql -X -v ON_ERROR_STOP=1 --single-transaction -U envoy -d envoy_phase0 \
            -f "$work/restore.sql" >/dev/null
    ' < "$state/source.backup"
}

switch_proxy() {
    local previous next
    curl -fsS --noproxy '*' --max-time 15 "http://$node_upstream/app/" >/dev/null
    if [[ ! -e $state/upstream.before-cutover.caddy ]]; then
        cp -- "$upstream_file" "$state/upstream.before-cutover.caddy"
    fi
    previous=$(mktemp "${upstream_file}.XXXXXX")
    next=$(mktemp "${upstream_file}.XXXXXX")
    cp --preserve=mode -- "$upstream_file" "$previous"
    chmod 0644 "$next"
    printf 'reverse_proxy %s\n' "$node_upstream" > "$next"
    mv -- "$next" "$upstream_file"
    if ! caddy reload --config "$ENVOY_CADDY_CONFIG" --adapter caddyfile; then
        mv -- "$previous" "$upstream_file"
        return 1
    fi
    rm -f -- "$previous"
    curl -fsS --retry 3 --max-time 15 "$miniapp_url" >/dev/null
}
