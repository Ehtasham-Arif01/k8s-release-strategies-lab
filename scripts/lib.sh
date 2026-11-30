#!/usr/bin/env bash
# shellcheck disable=SC2034  # settings below are used by the scripts that source this file
# Shared settings and helpers. Sourced by the other scripts.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE="${PROFILE:-release-lab}"                 # minikube profile = kubectl context
NS="release-lab"
HOST_HEADER="release-lab.local"
ARGO_ROLLOUTS_VERSION="${ARGO_ROLLOUTS_VERSION:-v1.10.2}"
K6_IMAGE="${K6_IMAGE:-grafana/k6:2.4.0}"
CURL_IMAGE="curlimages/curl:8.11.1"
RATE="${RATE:-25}"                                # requests per second (keep the host unsaturated)
PRE="${PRE:-30}"                                  # seconds of load before the release
POST="${POST:-45}"                                # seconds of load after it finishes
REPLICAS=4

kc() { kubectl --context "$PROFILE" "$@"; }
log() { printf '\033[1;34m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }
now() { date +%s.%N; }
ingress_url() { echo "http://$(minikube -p "$PROFILE" ip)"; }

# Count HTTP failures in N requests through the ingress.
count_failures() {
    local n="$1" url fail=0 code
    url="$(ingress_url)"
    for _ in $(seq 1 "$n"); do
        code=$(curl -s -o /dev/null -m 3 -w '%{http_code}' -H "Host: $HOST_HEADER" "$url/" || true)
        [[ "$code" == "200" ]] || fail=$((fail + 1))
    done
    echo "$fail"
}
