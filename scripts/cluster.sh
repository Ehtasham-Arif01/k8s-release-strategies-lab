#!/usr/bin/env bash
# Create or delete the lab cluster: minikube + ingress-nginx + Argo Rollouts + Prometheus.
#   scripts/cluster.sh up | down | status
# shellcheck source=scripts/lib.sh
source "$(dirname "$0")/lib.sh"

up() {
    if ! minikube -p "$PROFILE" status >/dev/null 2>&1; then
        log "starting minikube profile $PROFILE"
        minikube start -p "$PROFILE" --driver=docker --cpus="${CPUS:-3}" --memory="${MEMORY:-3500}" --addons=ingress
    fi
    minikube -p "$PROFILE" addons enable ingress >/dev/null
    log "waiting for ingress-nginx"
    kc -n ingress-nginx rollout status deploy/ingress-nginx-controller --timeout=300s

    log "installing Argo Rollouts $ARGO_ROLLOUTS_VERSION"
    kc create namespace argo-rollouts --dry-run=client -o yaml | kc apply -f - >/dev/null
    kc apply -n argo-rollouts --server-side --force-conflicts \
        -f "https://github.com/argoproj/argo-rollouts/releases/download/${ARGO_ROLLOUTS_VERSION}/install.yaml" >/dev/null
    kc -n argo-rollouts rollout status deploy/argo-rollouts --timeout=300s

    log "installing Prometheus"
    kc apply -f "$ROOT/k8s/platform/namespace.yaml" -f "$ROOT/k8s/platform/prometheus.yaml" >/dev/null
    kc -n monitoring rollout status deploy/prometheus --timeout=300s

    log "pre-pulling images (so pull time never shows up in a measurement)"
    minikube -p "$PROFILE" image pull "$CURL_IMAGE"
    docker pull -q "$K6_IMAGE" >/dev/null
    log "cluster ready: $(kc version -o json | jq -r .serverVersion.gitVersion), ingress at $(ingress_url)"
}

case "${1:-up}" in
    up) up ;;
    down) minikube delete -p "$PROFILE" ;;
    status) minikube -p "$PROFILE" status; kc get pods -A ;;
    *) die "usage: $0 up|down|status" ;;
esac
