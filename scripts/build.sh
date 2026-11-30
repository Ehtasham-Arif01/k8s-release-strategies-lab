#!/usr/bin/env bash
# Build the three releases on the host and load them into the cluster (no registry needed;
# works with any container runtime - minikube's default is containerd).
#   v1      baseline
#   v2      healthy new release
#   v3-bad  passes every health check, but fails BAD_FAILURE_RATE of real requests
#           and adds BAD_LATENCY_MS of latency - a bug that slipped through CI
# shellcheck source=scripts/lib.sh
source "$(dirname "$0")/lib.sh"
BAD_FAILURE_RATE="${BAD_FAILURE_RATE:-0.3}"
BAD_LATENCY_MS="${BAD_LATENCY_MS:-150}"

build() {
    log "building release-lab:$1"
    docker build -q -t "release-lab:$1" --build-arg "APP_VERSION=$1" \
        --build-arg "FAILURE_RATE=$2" --build-arg "EXTRA_LATENCY_MS=$3" "$ROOT/app" >/dev/null
    minikube -p "$PROFILE" image load --overwrite=true "release-lab:$1"
}
build v1 0 0
build v2 0 0
build v3-bad "$BAD_FAILURE_RATE" "$BAD_LATENCY_MS"
minikube -p "$PROFILE" image ls | grep release-lab
