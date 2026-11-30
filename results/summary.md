# Results

Kubernetes v1.37.0 · Argo Rollouts v1.10.2 · grafana/k6:2.4.0 · 25 req/s constant load · 4 replicas · medians across repeats (range in brackets)

## Healthy release (v1 → v2)

| Strategy | Runs | Failed requests | Error budget burned | p99 latency | Time to full rollout | Peak extra pods | Extra pod-seconds |
|---|---|---|---|---|---|---|---|
| Rolling (naive) | 1 | 27 | 1.442 % | 3000.6 ms | 22.3 s | 1 | 13 |
| Rolling + probes | 1 | 3 | 0.134 % | 49.4 ms | 38.2 s | 1 | 22 |
| Rolling (production-grade) | 1 | 0 | 0 % | 31.1 ms | 52.1 s | 1 | 31 |
| Blue-green | 1 | 0 | 0 % | 29.3 ms | 35.7 s | 4 | 192 |
| Canary | 1 | 0 | 0 % | 30.1 ms | 124.4 s | 4 | 246 |

## Broken release (v1 → v3-bad: passes health checks, fails part of real traffic)

| Strategy | Runs | Requests served by bad version | Blast radius | Failed requests | Time to detect | Time to recover | Human needed |
|---|---|---|---|---|---|---|---|
| Rolling (production-grade) | 1 | 2097 | 40.41 % | 609 | 67.8 s | 163.6 s | no |
| Blue-green | 1 | 0 | 0 % | 0 | 70.5 s | 0 s | no |
| Canary | 1 | 70 | 3.38 % | 29 | 37.8 s | 41.8 s | no |

Definitions: see `analysis/analyze.py`. Raw data: `results/raw/<strategy>/<version>/run-N/`.
