# k8s-release-strategies-lab

[![ci](https://github.com/Ehtasham-Arif01/k8s-release-strategies-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/Ehtasham-Arif01/k8s-release-strategies-lab/actions/workflows/ci.yml)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Argo%20Rollouts-326CE5?logo=kubernetes&logoColor=white)
![Prometheus](https://img.shields.io/badge/Prometheus-analysis-E6522C?logo=prometheus&logoColor=white)
![k6](https://img.shields.io/badge/k6-load%20testing-7D64FF?logo=k6&logoColor=white)
![Go](https://img.shields.io/badge/Go-app-00ADD8?logo=go&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

**Rolling vs blue-green vs canary — measured, not assumed.**

A reproducible experiment that puts a Kubernetes service under constant load, ships releases through five
strategies — including a deliberately broken release that passes every health check — and counts every
request that failed or reached the bad version.

![Shipping a broken release](results/charts/hero_broken_release.png)

> Companion code for the article **"I Broke Production on Purpose: Rolling vs Blue-Green vs Canary Deployments,
> Measured Under Load"** by [Ehtasham Arif](https://www.linkedin.com/in/ehtasham-arif01/) on
> [Medium](https://medium.com/@ehtashamarif).

---

## What it measures

| Question | Metric |
|---|---|
| Is a rolling update really zero-downtime? | failed requests and p99 latency during a **healthy** release |
| How many users does a bad release hurt? | requests served by the bad version (**blast radius**) and failed requests |
| How fast is a bad release stopped? | time to detect, time to recover (last request served by the bad version) |
| What does each strategy cost? | peak extra pods and extra pod-seconds during the release |

## Results

Latest run: see **[`results/summary.md`](results/summary.md)** (medians across repeats, ranges in brackets) and
the charts in [`results/charts/`](results/charts/).

<!-- RESULTS:START -->
Kubernetes v1.37.0 · Argo Rollouts v1.10.2 · grafana/k6:2.4.0 · 25 req/s constant load · 4 replicas · medians across repeats (range in brackets)

### Healthy release (v1 → v2)

| Strategy | Runs | Failed requests | Error budget burned | p99 latency | Time to full rollout | Peak extra pods | Extra pod-seconds |
|---|---|---|---|---|---|---|---|
| Rolling (naive) | 1 | 27 | 1.442 % | 3000.6 ms | 22.3 s | 1 | 13 |
| Rolling + probes | 1 | 3 | 0.134 % | 49.4 ms | 38.2 s | 1 | 22 |
| Rolling (production-grade) | 1 | 0 | 0 % | 31.1 ms | 52.1 s | 1 | 31 |
| Blue-green | 1 | 0 | 0 % | 29.3 ms | 35.7 s | 4 | 192 |
| Canary | 1 | 0 | 0 % | 30.1 ms | 124.4 s | 4 | 246 |

### Broken release (v1 → v3-bad: passes health checks, fails part of real traffic)

| Strategy | Runs | Requests served by bad version | Blast radius | Failed requests | Time to detect | Time to recover | Human needed |
|---|---|---|---|---|---|---|---|
| Rolling (production-grade) | 1 | 2097 | 40.41 % | 609 | 67.8 s | 163.6 s | no |
| Blue-green | 1 | 0 | 0 % | 0 | 70.5 s | 0 s | no |
| Canary | 1 | 70 | 3.38 % | 29 | 37.8 s | 41.8 s | no |


<!-- RESULTS:END -->

## The test bench

```
k6 (constant load, records status + serving version per request)
  │
  ▼
ingress-nginx ──► Service(s) ──► release-lab pods (v1 / v2 / v3-bad)
                     ▲                  │ /metrics
Argo Rollouts ───────┘                  ▼
  └── AnalysisRun ◄──────────────── Prometheus
```

| Component | Role |
|---|---|
| `app/` | Go service (stdlib only, distroless, ~15 MB). Every response carries `X-App-Version`. Configurable failure rate, latency, boot time and graceful shutdown |
| `v1`, `v2` | Baseline and healthy release |
| `v3-bad` | Starts fine and passes readiness/liveness, but fails **30 %** of real requests and adds **150 ms** — a bug that slipped through CI |
| `k8s/rolling/` | Three Deployments: **naive** (defaults, no probes, no graceful shutdown), **probes**, **production-grade** (`maxUnavailable: 0`, probes, `preStop`, graceful shutdown) |
| `k8s/bluegreen/` | Argo Rollouts blue-green; promotion gated by a smoke-test Job against the preview Service |
| `k8s/canary/` | Argo Rollouts canary with NGINX traffic splitting (10 → 25 → 50 → 100 %) and a Prometheus error-rate analysis that aborts on the first failure |
| `load/steady.js` | k6 constant-arrival-rate load |
| `scripts/` | Cluster setup, image build, one measured run, the full matrix |
| `dashboard/` | Live browser view of pods, traffic, errors and rollout state (`make dashboard`) |
| `analysis/` | Per-run metrics (`analyze.py`) and the report with charts (`report.py`) |

## Run it

Requirements: Docker, minikube, kubectl, jq, Python 3 (+ `matplotlib` for charts). 4 CPU cores and 8 GB RAM recommended.

```bash
git clone https://github.com/Ehtasham-Arif01/k8s-release-strategies-lab.git
cd k8s-release-strategies-lab

make cluster    # minikube + ingress-nginx + Argo Rollouts + Prometheus (~5 min the first time)
make build      # build v1, v2, v3-bad and load them into the cluster
                # (or: make pull  - use the prebuilt images from GHCR)

make run STRATEGY=canary VERSION=v3-bad      # one measured release (~3 min)
make all REPEATS=3                           # the full matrix (~25 min per repeat)
make report                                  # results/summary.md + results/charts/
make down                                    # delete the cluster
```

Strategies: `rolling-naive`, `rolling-probes`, `rolling-production`, `bluegreen`, `canary`.
Versions: `v2` (healthy), `v3-bad` (broken). Tunables: `RATE` (default 25 req/s), `PRE` (30 s of load before the
release), `POST` (45 s after), `BAD_FAILURE_RATE`, `BAD_LATENCY_MS`.

### One run, step by step

1. Delete whatever ran before and deploy **v1** with the chosen strategy; wait until traffic through the ingress is clean.
2. Start a pod counter (1 s) and **k6** at a constant rate.
3. After `PRE` seconds, trigger the release (`kubectl set image` / patch the Rollout) and record every event.
4. Wait until the release completes, is **aborted** by analysis, or — for rolling updates — fails the automatic
   post-deploy smoke test and is **rolled back** with `kubectl rollout undo`.
5. Keep the load running for `POST` seconds, stop k6, compute the metrics.

Every run leaves its raw data in `results/raw/<strategy>/<version>/run-N/`: per-request CSV (k6), events, pod
counts, final cluster state and AnalysisRuns.

## Watch it live

`make dashboard` starts a small local page at **http://localhost:8090**. Keep it open in a browser while a
release runs (`make run ...` in another terminal) and you can watch the release break and recover.

| Canary: 10 % of traffic on the broken version | Canary: aborted by analysis |
|:---:|:---:|
| ![Canary at 10 %](docs/images/dashboard-canary-10pct.png) | ![Canary aborted](docs/images/dashboard-canary-aborted.png) |
| **Rolling: the broken version spreads pod by pod** | **Rolling: every pod ran it, now the rollback starts** |
| ![Rolling update spreading](docs/images/dashboard-rolling-spreading.png) | ![Rolling update complete](docs/images/dashboard-rolling-all-bad.png) |
| **Blue-green: green tested privately** | **Blue-green: smoke test failed, users never saw it** |
| ![Blue-green preview](docs/images/dashboard-bluegreen-preview.png) | ![Blue-green aborted](docs/images/dashboard-bluegreen-aborted.png) |

What the page shows:

- **Pods**, coloured by version (blue v1, green v2, amber v3-bad), with their role (`stable`/`canary`,
  `active`/`preview`, `old`/`new`). Starting pods are dashed and terminating pods fade out.
- **Every request** the page sends through the ingress (10 req/s by default, adjustable). Red squares are errors.
- **Requests per second** for the last 2 minutes, stacked by version, with errors on top.
- **What's happening now**: the rollout phase, canary weight and a plain-English explanation.
- **Kubernetes events**: scale-ups, traffic weight changes, aborted analysis runs, failed probes.
- **Release scorecard**: one row per finished `make run` (read from the k6 results), so after running all
  three strategies you can compare requests on the bad version, failed requests and time to recover side by side.
  On the chart, the setup between runs is shaded as *reset* and each release start is marked.

The page talks to a small Python server (`dashboard/server.py`, standard library only). The server forwards
each request to the ingress and reads the cluster state with `kubectl`. Dashboard traffic is not part of the
k6 measurement. For the cleanest numbers, close the page during `make all`.

## Prebuilt images

CI publishes every release to GitHub Container Registry for `linux/amd64` and `linux/arm64`:

| Image | Behaviour |
|---|---|
| `ghcr.io/ehtasham-arif01/release-lab:v1` | baseline |
| `ghcr.io/ehtasham-arif01/release-lab:v2` | healthy new release |
| `ghcr.io/ehtasham-arif01/release-lab:v3-bad` | **intentionally broken**: fails 30 % of requests, +150 ms. For experiments only |

`make pull` downloads them and loads them into the cluster, so you can skip `make build`.

## Notes on fairness

- Same replica count (4), resources, boot time (3 s) and load for every strategy.
- Images are pre-loaded, so pull time never appears in a measurement.
- Run on a quiet machine: CPU starvation makes probes time out and shows up as failed requests that have nothing to do
  with the strategy. The default rate (25 req/s) is chosen to keep a 4-core laptop unsaturated.
- Numbers from a single-node minikube are about **relative** behaviour, not absolute production latency.

## Licence

MIT — see [LICENSE](LICENSE).
