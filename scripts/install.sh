#!/usr/bin/env bash
set -euo pipefail

releases_url=https://api.github.com/repos/vladislavovichi/Envoy/releases/latest

install_wheel() {
  uv tool install --upgrade --python 3.15 "$1"
}

update_envoy() (
  local tag=$1 deployment_dir=$2
  local version current_version wheel assets_url download_dir lock_fd envoy_bin
  export PATH="$HOME/.local/bin:$PATH"
  cd -- "$deployment_dir"
  if [[ ! -f envoy.toml ]]; then
    printf 'Envoy configuration is missing in %s\n' "$PWD" >&2
    exit 1
  fi
  exec {lock_fd}>.envoy-update.lock
  flock -w 300 "$lock_fd"

  version=${tag#v}
  envoy_bin="$(uv tool dir --bin)/envoy"
  current_version=$("$envoy_bin" --version)
  if [[ "$current_version" != "$version" &&
        "$(printf '%s\n' "$version" "$current_version" | LC_ALL=C sort -V | tail -n 1)" == "$current_version" ]]; then
    printf 'Skipping %s because Envoy %s is already installed.\n' "$tag" "$current_version"
    exit 0
  fi

  uv run --no-project --python 3.15 -- python - <<'PY' || exit 1
import tomllib

try:
    with open("envoy.toml", "rb") as config:
        tomllib.load(config)
except (OSError, ValueError) as error:
    raise SystemExit(f"Invalid envoy.toml: {error}") from None
PY

  if [[ "$current_version" != "$version" ]]; then
    wheel="envoy-${version}-py3-none-any.whl"
    assets_url="https://github.com/vladislavovichi/Envoy/releases/download/$tag"
    download_dir=$(mktemp -d)
    trap 'rm -rf -- "$download_dir"' EXIT
    curl -fsSL -o "$download_dir/$wheel" "$assets_url/$wheel"
    curl -fsSL -o "$download_dir/SHA256SUMS" "$assets_url/SHA256SUMS"
    (
      cd -- "$download_dir"
      awk -v wheel="$wheel" '$2 == wheel {print}' SHA256SUMS | sha256sum --strict --check
    )

    "$envoy_bin" stop bot
    "$envoy_bin" stop caila
    install_wheel "$download_dir/$wheel"
    if [[ "$("$envoy_bin" --version)" != "$version" ]]; then
      printf 'Expected Envoy version %s after installation.\n' "$version" >&2
      exit 1
    fi
  fi
  "$envoy_bin" up all --migrate
  "$envoy_bin" status all
)

if [[ "${1:-}" == --update ]]; then
  if (( $# < 2 || $# > 3 )) || [[ ! "$2" =~ ^v(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}$ ]]; then
    printf 'Usage: %s --update vX.Y.Z [deployment-directory]\n' "${0##*/}" >&2
    exit 2
  fi
  update_envoy "$2" "${3:-"$HOME/envoy"}"
  exit
fi

if (( $# > 1 )); then
  printf 'Usage: %s [deployment-directory]\n' "${0##*/}" >&2
  exit 2
fi

deployment_dir=${1:-"$HOME/envoy"}
wheel_url=$(curl -fsSL "$releases_url" |
  jq -er '.assets[] | select(.name | test("^envoy-.*[.]whl$")) | .browser_download_url')

install_wheel "$wheel_url"
envoy_bin="$(uv tool dir --bin)/envoy"

mkdir -p -- "$deployment_dir"
cd -- "$deployment_dir"
"$envoy_bin" init bot --no-input

printf '\ncd %q\n%q init db\n%q init redis\n%q init bot\n%q up all\n' "$PWD" "$envoy_bin" "$envoy_bin" "$envoy_bin" "$envoy_bin"
