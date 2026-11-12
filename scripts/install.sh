#!/usr/bin/env bash
set -euo pipefail

if (( $# > 1 )); then
  printf 'Usage: %s [deployment-directory]\n' "${0##*/}" >&2
  exit 2
fi

deployment_dir=${1:-"$HOME/envoy"}
wheel_url=$(curl -fsSL https://api.github.com/repos/vladislavovichi/Envoy/releases/latest |
  jq -er '.assets[] | select(.name | test("^envoy-.*[.]whl$")) | .browser_download_url')

uv tool install --upgrade --python 3.15 "$wheel_url"
envoy_bin="$(uv tool dir --bin)/envoy"

mkdir -p -- "$deployment_dir"
cd -- "$deployment_dir"
"$envoy_bin" init bot --no-input

printf '\ncd %q\n%q init db\n%q init bot\n%q up all\n' "$PWD" "$envoy_bin" "$envoy_bin" "$envoy_bin"
