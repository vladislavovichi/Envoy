#!/usr/bin/env bash
set -euo pipefail

assets=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
source_dir=${ENVOY_KUBE_SOURCE:-$PWD}
profile=${ENVOY_KUBE_PROFILE:-envoy}
context=${ENVOY_KUBE_CONTEXT:-$profile}
namespace=${ENVOY_KUBE_NAMESPACE:-envoy}
settings=${ENVOY_KUBE_CONFIG:-$assets/envoy.toml}
secrets=${ENVOY_KUBE_SECRETS:-$PWD/.env}
timeout=${ENVOY_KUBE_TIMEOUT:-8m}
cluster=(kubectl --context "$context")
k=("${cluster[@]}" --namespace "$namespace")
workload=statefulset/envoy

usage() {
    cat <<'HELP'
Usage: envoy kube COMMAND [ARGS]

  start [ARGS]            Start a dedicated Minikube profile
  config                  Print the Kubernetes configuration template
  prepare                 Provision PostgreSQL and Redis for a data import
  build IMAGE             Build a tagged image in the Minikube profile
  up [IMAGE]              Build locally or use an immutable, prebuilt image
  render IMAGE            Render app manifests without contacting a cluster
  status                  Show workloads, services and volumes
  logs [CONTAINER] [...]  Show app, caila, migrate or status logs
  restart                 Restart the runtime and wait for readiness
  stop                    Stop the runtime and retain databases and volumes
  open [PORT]             Forward the Mini App to loopback (default 8080)
  metrics [PORT]          Forward app metrics to loopback (default 9108)
  expose                  Create a NodePort for a host HTTPS reverse proxy
  backup                  Stream a PostgreSQL archive to stdout

ENVOY_KUBE_PROFILE, ENVOY_KUBE_CONTEXT, ENVOY_KUBE_NAMESPACE
ENVOY_KUBE_CONFIG, ENVOY_KUBE_SECRETS, ENVOY_KUBE_TIMEOUT, ENVOY_KUBE_PYTHON
ENVOY_KUBE_SOURCE
HELP
}

stage_app() {
    local image=$1 tag name digest
    if [[ $image =~ ^([a-zA-Z0-9._:/-]+)@(sha256:[a-f0-9]{64})$ ]]; then
        name=${BASH_REMATCH[1]}
        digest=${BASH_REMATCH[2]}
    elif [[ $image =~ ^([a-zA-Z0-9._:/-]+):([a-zA-Z0-9_][a-zA-Z0-9_.-]*)$ && ${BASH_REMATCH[2]} != latest ]]; then
        name=${BASH_REMATCH[1]}
        tag=${BASH_REMATCH[2]}
    else
        echo 'Use a versioned image tag or a sha256 digest.' >&2
        exit 2
    fi

    cp "$assets"/app/*.yaml "$stage/"
    cp "$assets/app/collect_status.py" "$stage/"
    cp "$assets/connect_postgres.py" "$stage/"
    cp -- "$settings" "$stage/envoy.toml"
    cat > "$stage/kustomization.yaml" <<YAML
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources: [services.yaml, status-access.yaml, runtime.yaml]
configMapGenerator:
  - name: envoy-config
    files: [envoy.toml, collect_status.py, connect_postgres.py]
images:
  - name: envoy-runtime
    newName: "$name"
YAML
    if [[ -n ${digest:-} ]]; then
        printf '    digest: "%s"\n' "$digest" >> "$stage/kustomization.yaml"
    else
        printf '    newTag: "%s"\n' "$tag" >> "$stage/kustomization.yaml"
    fi
}

build_image() {
    local image=$1 images
    if [[ $context != "$profile" ]]; then
        echo 'Pass a prebuilt image when using a different Kubernetes context.' >&2
        return 2
    fi
    if [[ ! -f $source_dir/docker/Dockerfile ]]; then
        echo 'Set ENVOY_KUBE_SOURCE to the source checkout or pass a prebuilt image.' >&2
        return 2
    fi
    (
        cd -- "$source_dir"
        minikube --profile "$profile" image build -t "$image" -f docker/Dockerfile .
    )
    images=$(minikube --profile "$profile" image ls)
    if ! grep -Fxq -e "$image" -e "docker.io/library/$image" <<< "$images"; then
        echo "Minikube did not load the built image: $image" >&2
        return 1
    fi
}

python_for_config() {
    local candidate
    for candidate in "${ENVOY_KUBE_PYTHON:-python3}" "$source_dir/.venv/bin/python" python3.13 python3.12 python3.11; do
        if "$candidate" -c 'import tomllib' 2>/dev/null; then
            printf '%s\n' "$candidate"
            return
        fi
    done
    echo 'Install Python 3.11+ or set ENVOY_KUBE_PYTHON to its executable.' >&2
    return 1
}

validate_config() {
    "$python" - "$settings" "$assets/envoy.toml" "$secrets" <<'PY'
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

config, required = [tomllib.loads(Path(path).read_text()) for path in sys.argv[1:3]]
for key, value in required.items():
    if key != "incident_diagnostics" and config.get(key) != value:
        sys.exit(f"Set {key} to {value!r} in the Kubernetes TOML config.")
if not config.get("owner_ids"):
    sys.exit("Set owner_ids in the Kubernetes TOML config.")
url = urlsplit(config.get("miniapp_url", ""))
if url.scheme != "https" or not url.hostname or url.path != "/app/" or url.query or url.fragment:
    sys.exit("Set miniapp_url to https://<public-host>/app/.")
keys = ("ENVOY_AGENT_KEY", "ENVOY_MASTER_KEY", "ENVOY_BOT_TOKEN",
        "ENVOY_CAILA_API_KEY", "ENVOY_POSTGRES_PASSWORD")
values = {}
for line in Path(sys.argv[3]).read_text().splitlines():
    key, sep, value = line.partition("=")
    if sep and key in keys:
        if key in values or not value or value != value.strip() or value[0] in ('"', "'"):
            sys.exit(f"Use one unquoted KEY=value line for {key}.")
        values[key] = value
for key in keys:
    if key not in values:
        sys.exit(f"Missing {key} in the Kubernetes secrets file.")
    print(f"{key}={values[key]}")
PY
}

case ${1:-help} in
    start)
        shift
        minikube start --profile "$profile" --driver=docker --keep-context --cpus=3 --memory=4096 "$@"
        ;;
    config)
        cat "$assets/envoy.toml"
        ;;
    build|up|prepare|render)
        image=${2:-}
        if (( $# > 2 )) || [[ $1 == prepare && $# != 1 ]]; then
            usage >&2
            exit 2
        fi
        if [[ $1 == up && -z $image ]]; then
            image="envoy-runtime:$(date -u +%Y%m%d%H%M%S)-$$"
            local_build=true
        fi
        stage=$(mktemp -d)
        trap 'rm -rf -- "$stage"' EXIT
        if [[ $1 != prepare ]]; then
            stage_app "$image"
        fi
        if [[ $1 == build || ${local_build:-} == true ]]; then
            build_image "$image"
            if [[ $1 == build ]]; then exit 0; fi
        fi
        if [[ $1 != render ]]; then
            umask 077
            python=$(python_for_config)
            validate_config > "$stage/secrets.env"
            "${cluster[@]}" create namespace "$namespace" --dry-run=client -o yaml |
                "${cluster[@]}" apply --server-side -f -
            "${k[@]}" create secret generic envoy-secrets --from-env-file="$stage/secrets.env" \
                --dry-run=client -o json > "$stage/secret.json"
            "$python" - "$stage/secret.json" <<'PY' | "${k[@]}" apply --server-side -f -
import json
import sys

with open(sys.argv[1]) as source:
    manifest = json.load(source)
manifest["immutable"] = True
print(json.dumps(manifest))
PY
            "${k[@]}" apply -k "$assets/data"
            "${k[@]}" rollout status statefulset/postgres --timeout="$timeout"
            "${k[@]}" rollout status deployment/redis --timeout="$timeout"
            if [[ $1 == prepare ]]; then exit 0; fi
        fi
        if [[ $1 == render ]]; then
            kubectl kustomize "$stage"
        else
            "${k[@]}" apply -k "$stage"
            "${k[@]}" rollout status "$workload" --timeout="$timeout"
        fi
        ;;
    status)
        "${k[@]}" get statefulsets,deployments,pods,services,pvc
        ;;
    logs)
        shift
        container=app
        if [[ -n ${1:-} && $1 != -* ]]; then
            container=$1
            shift
        fi
        "${k[@]}" logs pod/envoy-0 -c "$container" "$@"
        ;;
    restart)
        replicas=$("${k[@]}" get "$workload" -o jsonpath='{.spec.replicas}')
        if [[ $replicas == 0 ]]; then
            "${k[@]}" scale "$workload" --replicas=1
        else
            "${k[@]}" rollout restart "$workload"
        fi
        "${k[@]}" rollout status "$workload" --timeout="$timeout"
        ;;
    stop)
        "${k[@]}" scale "$workload" --replicas=0
        pod=$("${k[@]}" get pod envoy-0 --ignore-not-found -o name)
        if [[ -n $pod ]]; then
            "${k[@]}" wait --for=delete "$pod" --timeout="$timeout"
        fi
        ;;
    backup)
        "${k[@]}" exec postgres-0 -- pg_dump -U envoy -d envoy_phase0 --format=custom
        ;;
    expose)
        if [[ $context != "$profile" ]]; then
            echo 'Use a cluster ingress controller outside the Minikube profile.' >&2
            exit 2
        fi
        "${k[@]}" apply -f "$assets/edge.yaml" >&2
        node_ip=$(minikube --profile "$profile" ip)
        printf 'Caddy upstream: %s:30080\n' "$node_ip"
        ;;
    open)
        "${k[@]}" port-forward service/envoy "${2:-8080}:8080"
        ;;
    metrics)
        "${k[@]}" port-forward service/envoy-metrics "${2:-9108}:9108"
        ;;
    help|-h|--help)
        usage
        ;;
    *)
        usage >&2
        exit 2
        ;;
esac
