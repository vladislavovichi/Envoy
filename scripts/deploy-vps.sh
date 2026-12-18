#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
tag=$1
revision=$2
deployment_dir=${3:-"$HOME/envoy"}
cutover_tag=${4:-}
export PATH="$HOME/.local/bin:$PATH"

cd -- "$deployment_dir"
umask 077
exec {lock_fd}>.envoy-deploy.lock
flock -w 300 "$lock_fd"

state=$PWD/.envoy-kubernetes
if [[ ! -s $state/release && ! -s $state/pending && $cutover_tag != "$tag" ]]; then
    bash "$source_dir/scripts/install.sh" --update "$tag" "$PWD"
    exit
fi
if [[ -s $state/pending && $(<"$state/pending") != "$tag" && ! -s $state/release ]]; then
    echo "Complete the Kubernetes cutover for $(<"$state/pending") first." >&2
    exit 1
fi
if [[ -s $state/release && $(printf '%s\n' "$tag" "$(<"$state/release")" | LC_ALL=C sort -V | tail -n 1) != "$tag" ]]; then
    echo "Skipping $tag because Kubernetes is already running a newer release."
    exit
fi

export ENVOY_KUBE_CONFIG=$state/envoy.toml
export ENVOY_KUBE_SECRETS=$state/secrets.env
export ENVOY_KUBE_TIMEOUT=${ENVOY_KUBE_TIMEOUT:-8m}
profile=${ENVOY_KUBE_PROFILE:-envoy}
context=${ENVOY_KUBE_CONTEXT:-$profile}
namespace=${ENVOY_KUBE_NAMESPACE:-envoy}
kube() { "$source_dir/scripts/envoy-kube" "$@"; }
k=(kubectl --context "$context" --namespace "$namespace")
image="envoy-runtime:$revision"

record() {
    printf '%s\n' "$tag" > "$state/$1.tmp"
    mv -- "$state/$1.tmp" "$state/$1"
}

if [[ ! -s $state/release ]]; then
    source "$source_dir/scripts/cutover-vps.sh"
    prepare_cutover
fi

if ! kubectl --context "$context" --request-timeout=5s get --raw=/readyz >/dev/null 2>&1; then
    kube start
fi
if ! minikube --profile "$profile" image ls | grep -Fx -e "$image" -e "docker.io/library/$image" >/dev/null; then
    kube build "$image"
fi
if [[ ! -s $state/release ]]; then
    transfer_database
fi
kube up "$image"
if [[ ! -s $state/release ]]; then
    switch_proxy
fi
kube status
record release
rm -f -- "$state/pending"
