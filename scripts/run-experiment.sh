#!/usr/bin/env bash
# Run ONE measured release.
#   scripts/run-experiment.sh <strategy> <version> [repeat]
#   strategy: rolling-naive | rolling-probes | rolling-production | bluegreen | canary
#   version:  v2 (healthy) | v3-bad (broken)
#
# Timeline: reset to v1 -> steady load starts -> PRE s -> release -> wait until it finishes
# (or is aborted / rolled back) -> POST s -> stop load -> analyse.
# Rolling strategies use an automatic smoke test after the rollout, like a typical
# CD pipeline: on failure it runs `kubectl rollout undo`.
# shellcheck source=scripts/lib.sh
source "$(dirname "$0")/lib.sh"

STRATEGY="${1:?strategy}"; VERSION="${2:?version}"; REPEAT="${3:-1}"
case "$STRATEGY" in
    rolling-naive)      KIND=deployment; FILES=(rolling/service.yaml rolling/naive.yaml) ;;
    rolling-probes)     KIND=deployment; FILES=(rolling/service.yaml rolling/probes.yaml) ;;
    rolling-production) KIND=deployment; FILES=(rolling/service.yaml rolling/production.yaml) ;;
    bluegreen)          KIND=rollout; FILES=(bluegreen/services.yaml bluegreen/analysis.yaml bluegreen/rollout.yaml) ;;
    canary)             KIND=rollout; FILES=(canary/services.yaml canary/analysis.yaml canary/rollout.yaml) ;;
    *) die "unknown strategy $STRATEGY" ;;
esac
[[ "$VERSION" == v2 || "$VERSION" == v3-bad ]] || die "version must be v2 or v3-bad"

RUN_DIR="$ROOT/results/raw/$STRATEGY/$VERSION/run-$REPEAT"
rm -rf "$RUN_DIR"; mkdir -p "$RUN_DIR"
EVENTS="$RUN_DIR/events.jsonl"
mark() { printf '{"t": %s, "event": "%s"}\n' "$(now)" "$1" >>"$EVENTS"; log "event: $1"; }

# ------------------------------------------------------------------ 1. reset to v1
log "== $STRATEGY / $VERSION / run $REPEAT =="
kc -n "$NS" delete rollout,deployment,service,ingress,analysistemplate,analysisrun,job \
    --all --ignore-not-found --wait=true >/dev/null 2>&1 || true
kc -n "$NS" wait --for=delete pod -l app=release-lab --timeout=180s >/dev/null 2>&1 || true
for f in "${FILES[@]}"; do kc apply -f "$ROOT/k8s/$f" >/dev/null; done

if [[ "$KIND" == deployment ]]; then
    kc -n "$NS" rollout status deploy/release-lab --timeout=180s >/dev/null
else
    for _ in $(seq 1 180); do
        [[ "$(kc -n "$NS" get rollout release-lab -o jsonpath='{.status.phase}' 2>/dev/null)" == Healthy ]] && break
        sleep 1
    done
fi
log "baseline v1 running; waiting for clean traffic through the ingress"
for _ in $(seq 1 60); do
    [[ "$(count_failures 20)" == 0 ]] && break
    sleep 2
done
sleep 5

# ------------------------------------------------------------------ 2. pod counter + load
(
    while true; do
        n=$(kc -n "$NS" get pods -l app=release-lab \
            -o jsonpath='{range .items[*]}{.metadata.deletionTimestamp}{"\n"}{end}' 2>/dev/null | grep -c '^$' || true)
        printf '%s,%s\n' "$(now)" "$n"
        sleep 1
    done
) >"$RUN_DIR/pods.csv" &
POLLER=$!

K6_NAME="k6-$STRATEGY-$VERSION-$REPEAT"
docker rm -f "$K6_NAME" >/dev/null 2>&1 || true
mark load_start
docker run --rm --name "$K6_NAME" --network host --user "$(id -u):$(id -g)" \
    -v "$RUN_DIR:/out" -v "$ROOT/load:/scripts:ro" \
    -e TARGET="$(ingress_url)" -e HOST="$HOST_HEADER" -e RATE="$RATE" -e DURATION=900s \
    -e K6_CSV_TIME_FORMAT=unix_milli \
    "$K6_IMAGE" run --quiet --no-usage-report --out csv=/out/k6.csv /scripts/steady.js \
    >"$RUN_DIR/k6.log" 2>&1 &
K6_PID=$!
cleanup() { kill "$POLLER" 2>/dev/null || true; docker rm -f "$K6_NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT

sleep "$PRE"

# ------------------------------------------------------------------ 3. release
mark release_start
if [[ "$KIND" == deployment ]]; then
    kc -n "$NS" set image deploy/release-lab "app=release-lab:$VERSION" >/dev/null
    kc -n "$NS" rollout status deploy/release-lab --timeout=300s >/dev/null
    mark rollout_complete
    # automatic post-deploy smoke test, as in a typical CD pipeline
    failures=$(count_failures 50)
    if (( failures > 1 )); then
        mark detected
        kc -n "$NS" rollout undo deploy/release-lab >/dev/null
        kc -n "$NS" rollout status deploy/release-lab --timeout=300s >/dev/null
        mark recovered
    else
        mark smoke_passed
    fi
else
    stable_before=$(kc -n "$NS" get rollout release-lab -o jsonpath='{.status.stableRS}')
    kc -n "$NS" patch rollout release-lab --type=json \
        -p "[{\"op\":\"replace\",\"path\":\"/spec/template/spec/containers/0/image\",\"value\":\"release-lab:$VERSION\"}]" >/dev/null
    last=""
    for _ in $(seq 1 400); do
        st=$(kc -n "$NS" get rollout release-lab -o json)
        phase=$(jq -r '.status.phase // ""' <<<"$st")
        abort=$(jq -r '.status.abort // false' <<<"$st")
        # done = a NEW ReplicaSet became stable and the rollout is healthy again
        done_=$(jq -r --arg old "$stable_before" \
            'if (.status.stableRS != $old) and (.status.currentPodHash == .status.stableRS) and (.status.phase == "Healthy") then "yes" else "no" end' <<<"$st")
        [[ "$phase" != "$last" ]] && { mark "phase:$phase"; last="$phase"; }
        if [[ "$abort" == true || "$phase" == Degraded ]]; then
            mark detected
            mark recovered      # an abort sends traffic back to stable immediately
            break
        fi
        if [[ "$done_" == yes ]]; then
            mark rollout_complete
            break
        fi
        sleep 1
    done
fi
mark release_end

sleep "$POST"
mark load_stop
docker kill --signal=SIGINT "$K6_NAME" >/dev/null 2>&1 || true
wait "$K6_PID" || true
kill "$POLLER" 2>/dev/null || true

# ------------------------------------------------------------------ 4. metadata + analysis
kc -n "$NS" get rollout,deploy,rs,pods -o wide >"$RUN_DIR/final-state.txt" 2>&1 || true
[[ "$KIND" == rollout ]] && kc -n "$NS" get analysisrun -o yaml >"$RUN_DIR/analysisruns.yaml" 2>&1 || true
jq -n --arg s "$STRATEGY" --arg v "$VERSION" --argjson r "$REPEAT" --argjson rate "$RATE" \
      --argjson replicas "$REPLICAS" --argjson pre "$PRE" --argjson post "$POST" \
      --arg k8s "$(kc version -o json | jq -r .serverVersion.gitVersion)" \
      --arg argo "$ARGO_ROLLOUTS_VERSION" --arg k6 "$K6_IMAGE" \
      '{strategy:$s, version:$v, repeat:$r, rate:$rate, replicas:$replicas, pre_s:$pre, post_s:$post,
        kubernetes:$k8s, argo_rollouts:$argo, k6:$k6}' >"$RUN_DIR/meta.json"
python3 "$ROOT/analysis/analyze.py" "$RUN_DIR"
