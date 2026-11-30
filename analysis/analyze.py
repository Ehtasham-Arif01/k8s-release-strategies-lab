#!/usr/bin/env python3
"""Analyse ONE experiment run.

Reads   <run>/k6.csv  <run>/events.jsonl  <run>/pods.csv  <run>/meta.json
Writes  <run>/summary.json   metrics used in the blog tables
        <run>/timeline.csv   per-second totals, failures and versions (for the charts)

Definitions (all relative to the moment the release was triggered, t0):
  failed requests      HTTP status != 200 or no response at all, from t0 until the load stops
  error budget burned  failed / total in that window
  time to full rollout last response from a version other than the target, minus t0 (healthy)
  blast radius         requests answered by the bad version / total in the window (broken)
  time to detect       automated detection (smoke test failure or rollout abort) minus t0
  time to recover      last response from the bad version minus t0
  peak extra pods      most pods alive at once minus the desired replica count
  extra pod-seconds    capacity cost of the release: sum over seconds of pods above desired
"""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

GOOD = {"v1", "v2", "v3-bad"}


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def parse_tags(raw: str) -> dict[str, str]:
    return dict(kv.split("=", 1) for kv in raw.split("&") if "=" in kv)


def load_requests(path: Path):
    """One row per request: (t seconds, version, status, latency ms)."""
    counts, lats = [], []
    with path.open(newline="") as f:
        for row in csv.DictReader(f):
            name = row["metric_name"]
            if name not in ("lab_requests", "lab_latency"):
                continue
            tags = parse_tags(row.get("extra_tags", ""))
            item = (int(row["timestamp"]) / 1000.0, tags.get("ver", "none"), int(tags.get("code", "0")),
                    float(row["metric_value"]))
            (counts if name == "lab_requests" else lats).append(item)
    return counts, lats


def r(x, nd=2):
    return None if x is None else round(x, nd)


def analyse(run: Path) -> dict:
    meta = json.loads((run / "meta.json").read_text())
    events: dict[str, float] = {}
    for line in (run / "events.jsonl").read_text().splitlines():
        e = json.loads(line)
        events.setdefault(e["event"], e["t"])
    t0 = events["release_start"]
    t_stop = events.get("load_stop", float("inf"))
    target = meta["version"]

    reqs, lats = load_requests(run / "k6.csv")
    before = [q for q in reqs if q[0] < t0]
    window = [q for q in reqs if t0 <= q[0] <= t_stop]
    wlat = [q[3] for q in lats if t0 <= q[0] <= t_stop]
    failed = [q for q in window if q[2] != 200]

    by_version = Counter(q[1] for q in window)
    failure_kinds = Counter(
        "no_response" if q[2] == 0 else ("app_error" if q[1] in GOOD else f"proxy_{q[2]}") for q in failed)

    out = {
        **meta,
        "requests_total": len(window),
        "requests_failed": len(failed),
        "error_budget_burned_pct": r(100 * len(failed) / len(window), 3) if window else None,
        "failure_kinds": dict(failure_kinds),
        "baseline_failed": sum(1 for q in before if q[2] != 200),
        "latency_ms": {"p50": r(percentile(wlat, 50), 1), "p95": r(percentile(wlat, 95), 1),
                       "p99": r(percentile(wlat, 99), 1), "max": r(max(wlat), 1) if wlat else None},
        "served_by_version": dict(by_version),
        "events_s": {k: r(v - t0) for k, v in sorted(events.items(), key=lambda kv: kv[1])},
        "rollout_complete_s": r(events["rollout_complete"] - t0) if "rollout_complete" in events else None,
        "time_to_detect_s": r(events["detected"] - t0) if "detected" in events else None,
    }

    if target == "v3-bad":
        bad = [q for q in window if q[1] == "v3-bad"]
        out["blast_radius_requests"] = len(bad)
        out["blast_radius_pct"] = r(100 * len(bad) / len(window), 3) if window else None
        out["bad_version_errors"] = sum(1 for q in bad if q[2] != 200)
        out["time_to_recover_s"] = r(max(q[0] for q in bad) - t0) if bad else 0.0
    else:
        old = [q[0] for q in window if q[1] in GOOD and q[1] != target]
        new = [q[0] for q in window if q[1] == target]
        out["first_new_version_s"] = r(min(new) - t0) if new else None
        out["time_to_full_rollout_s"] = r(max(old) - t0) if old and new else None

    # capacity cost from the pod counter
    pods = []
    with (run / "pods.csv").open() as f:
        for line in f:
            t, n = line.strip().split(",")
            pods.append((float(t), int(n)))
    during = [n for t, n in pods if t0 <= t <= t_stop]
    replicas = meta["replicas"]
    out["peak_pods"] = max(during) if during else None
    out["peak_extra_pods"] = max(during) - replicas if during else None
    out["extra_pod_seconds"] = sum(max(0, n - replicas) for n in during)

    # per-second timeline for the charts
    buckets: dict[int, Counter] = defaultdict(Counter)
    for t, ver, code, _ in reqs:
        b = buckets[math.floor(t - t0)]
        b["total"] += 1
        b["ok" if code == 200 else "failed"] += 1
        b[ver] += 1
    cols = ["second", "total", "ok", "failed", "v1", "v2", "v3-bad", "none", "unknown"]
    with (run / "timeline.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for sec in sorted(buckets):
            w.writerow([sec] + [buckets[sec].get(c, 0) for c in cols[1:]])

    (run / "summary.json").write_text(json.dumps(out, indent=2) + "\n")
    return out


def main() -> None:
    for arg in sys.argv[1:]:
        s = analyse(Path(arg))
        print(f"\n  {s['strategy']} -> {s['version']} (run {s['repeat']})")
        print(f"    requests in window : {s['requests_total']}   failed: {s['requests_failed']}"
              f" ({s['error_budget_burned_pct']} %)   kinds: {s['failure_kinds']}")
        print(f"    latency ms         : {s['latency_ms']}")
        print(f"    served by version  : {s['served_by_version']}")
        if s["version"] == "v3-bad":
            print(f"    blast radius       : {s['blast_radius_requests']} req ({s['blast_radius_pct']} %)"
                  f"   detect: {s['time_to_detect_s']} s   recover: {s['time_to_recover_s']} s")
        else:
            print(f"    full rollout       : {s['time_to_full_rollout_s']} s")
        print(f"    peak extra pods    : {s['peak_extra_pods']}   extra pod-seconds: {s['extra_pod_seconds']}")


if __name__ == "__main__":
    main()
