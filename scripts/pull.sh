#!/usr/bin/env bash
# Pull the prebuilt releases from GHCR and load them into the cluster (instead of building).
# shellcheck source=scripts/lib.sh
source "$(dirname "$0")/lib.sh"
REGISTRY="${REGISTRY:-ghcr.io/ehtasham-arif01/release-lab}"

for v in v1 v2 v3-bad; do
    log "pulling $REGISTRY:$v"
    docker pull -q "$REGISTRY:$v" >/dev/null
    docker tag "$REGISTRY:$v" "release-lab:$v"
    minikube -p "$PROFILE" image load --overwrite=true "release-lab:$v"
done
minikube -p "$PROFILE" image ls | grep release-lab
