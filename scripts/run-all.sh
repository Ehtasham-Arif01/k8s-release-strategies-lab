#!/usr/bin/env bash
# The full experiment matrix, REPEATS times (default 3), then the report.
#   healthy release (v2): all five strategies
#   broken release (v3-bad): the three strategies a team would run in production
# shellcheck source=scripts/lib.sh
source "$(dirname "$0")/lib.sh"
REPEATS="${REPEATS:-3}"
HEALTHY=(rolling-naive rolling-probes rolling-production bluegreen canary)
BROKEN=(rolling-production bluegreen canary)

for r in $(seq 1 "$REPEATS"); do
    for s in "${HEALTHY[@]}"; do "$ROOT/scripts/run-experiment.sh" "$s" v2 "$r"; done
    for s in "${BROKEN[@]}"; do "$ROOT/scripts/run-experiment.sh" "$s" v3-bad "$r"; done
done
python3 "$ROOT/analysis/report.py"
