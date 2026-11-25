#!/usr/bin/env bash
set -euo pipefail

wheel_url=$(curl -fsSL https://api.github.com/repos/vladislavovichi/Envoy/releases/latest |
  jq -er '.assets[] | select(.name | test("^envoy-.*[.]whl$")) | .browser_download_url')

exec uv tool install --upgrade --python 3.15 "$wheel_url"
