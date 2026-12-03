#!/usr/bin/env bash
# Exercise the release installer offline, without touching an installed Envoy.
set -euo pipefail

installer="$(cd "$(dirname "$0")" && pwd)/install.sh"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
export HOME="$work"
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
fi
CLI
chmod +x envoy

uv() {
  case "$*" in
    "tool dir --bin") echo "$HOME" ;;
    "tool install --upgrade --python 3.15 "*/envoy-0.1.31-py3-none-any.whl)
      echo install >> commands
      echo 0.1.31 > version ;;
    *) return 1 ;;
  esac
}

curl() {
  case "$4" in
    */envoy-0.1.31-py3-none-any.whl) echo package > "$3" ;;
    */SHA256SUMS) (cd "$(dirname "$3")" && sha256sum *.whl) > "$3" ;;
    *) return 1 ;;
  esac
}

# The production entry point receives these arguments via SSH.
( source "$installer" --update v0.1.31 "$HOME" )
diff -u - commands <<'EXPECTED'
stop bot
stop caila
install
up all --migrate
status all
EXPECTED
