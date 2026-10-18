#!/bin/sh
set -eu

export POSTGRES_PASSWORD_FILE=/run/envoy-postgres/password
if [ ! -s "$POSTGRES_PASSWORD_FILE" ]; then
    password=${ENVOY_POSTGRES_PASSWORD:-}
    if [ -z "$password" ]; then
        if [ -s "$PGDATA/PG_VERSION" ]; then
            echo 'Set the existing ENVOY_POSTGRES_PASSWORD for the first start with the password volume.' >&2
            exit 1
        fi
        password=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
        test "${#password}" -eq 64
    fi
    temporary=$(mktemp "$POSTGRES_PASSWORD_FILE.XXXXXX")
    trap 'rm -f "$temporary"' EXIT
    printf '%s' "$password" > "$temporary"
    chmod 0444 "$temporary"
    mv -f "$temporary" "$POSTGRES_PASSWORD_FILE"
fi

unset ENVOY_POSTGRES_PASSWORD
exec docker-entrypoint.sh postgres "$@"
