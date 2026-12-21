#!/usr/bin/env bash
set -euo pipefail

deployer="$(cd "$(dirname "$0")" && pwd)/deploy-vps.sh"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
export ENVOY_TEST_BIN_DIR="$work"
cd "$work"
touch envoy.toml
echo 0.1.30 > version
cat > envoy <<'CLI'
#!/usr/bin/env bash
set -eu
if [[ "$1" == --version ]]; then
  cat version
else
  echo "$*" >> commands
  if [[ "$*" == "up all --migrate" && "${fail_start:-0}" == 1 ]]; then
    exit 1
  fi
fi
CLI
chmod +x envoy

uv() {
  case "$*" in
    "tool dir --bin") echo "$ENVOY_TEST_BIN_DIR" ;;
    "run --no-project --python 3.15 -- python -") python3 - ;;
    "tool install --upgrade --python 3.15 "*/envoy-0.1.31-py3-none-any.whl)
      echo install >> commands
      echo 0.1.31 > version ;;
    *) return 1 ;;
  esac
}

curl() {
  [[ "${fail_download:-0}" == 0 ]] || return 1
  case "$4" in
    */envoy-0.1.31-py3-none-any.whl) echo package > "$3" ;;
    */SHA256SUMS) (cd "$(dirname "$3")" && sha256sum *.whl) > "$3" ;;
    *) return 1 ;;
  esac
}
export -f uv curl

printf '%s\n' 'caila_model = "first"' 'miniapp_port = 8080' 'caila_model = "second"' > envoy.toml
if output=$(bash "$deployer" v0.1.31 "$work" 2>&1); then
  echo 'The update accepted invalid TOML.' >&2
  exit 1
fi
[[ "$output" == *'Invalid envoy.toml: Cannot overwrite a value (at line 3,'* ]]
[[ ! -e commands ]]
[[ "$(<version)" == 0.1.30 ]]

: > envoy.toml
if fail_start=1 bash "$deployer" v0.1.31 "$work"; then
  echo 'The update ignored a startup failure.' >&2
  exit 1
fi
diff -u - commands <<'EXPECTED'
stop bot
stop caila
install
up all --migrate
EXPECTED
[[ "$(<version)" == 0.1.31 ]]

: > commands
fail_download=1 bash "$deployer" v0.1.31 "$work"
diff -u - commands <<'EXPECTED'
up all --migrate
status all
EXPECTED
