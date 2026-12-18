#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
tag=$1
deployment_dir=${2:-"$HOME/envoy"}

cd -- "$deployment_dir"
umask 077
exec {lock_fd}>.envoy-deploy.lock
flock -w 300 "$lock_fd"

if [[ -s .envoy-kubernetes/release || -s .envoy-kubernetes/pending ]]; then
    echo 'This installation has Kubernetes migration state. Manage it manually before running a Compose update.' >&2
    exit 1
fi

exec bash "$source_dir/scripts/install.sh" --update "$tag" "$PWD"
