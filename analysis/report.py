#!/usr/bin/env python3
"""Aggregate every run under results/raw into tables and charts.

Writes
  results/summary.md      the tables used in the blog (medians across repeats, with ranges)
  results/summary.json    the same numbers, machine-readable
  results/charts/*.png    hero chart, healthy-release failures, bad-release impact, canary traffic shift
"""
from __future__ import annotations

import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "results" / "raw"
OUT = ROOT / "results"
CHARTS = OUT / "charts"

ORDER = ["rolling-naive", "rolling-probes", "rolling-production", "bluegreen", "canary"]
LABEL = {"rolling-naive": "Rolling (naive)", "rolling-probes": "Rolling + probes",
         "rolling-production": "Rolling (production-grade)", "bluegreen": "Blue-green", "canary": "Canary"}
NAVY, BLUE, TEAL, GREEN, RED, AMBER, GREY = "#0B1F3A", "#2B6CB0", "#0E7C7B", "#2F855A", "#C53030", "#B7791F", "#A0AEC0"
COLOR = {"rolling-naive": RED, "rolling-probes": AMBER, "rolling-production": BLUE, "bluegreen": TEAL, "canary": GREEN}


def load():
    runs = defaultdict(list)
    for p in sorted(RAW.glob("*/*/run-*/summary.json")):
        s = json.loads(p.read_text())
        s["_dir"] = p.parent
        runs[(s["strategy"], s["version"])].append(s)
    return runs


def med(rows, key):
    vals = [r[key] for r in rows if r.get(key) is not None]
    if not vals:
        return None, None
    m = statistics.median(vals)
    rng = (min(vals), max(vals)) if len(vals) > 1 else None
    return m, rng


def fmt(m, rng, unit="", nd=1):
    if m is None:
        return "—"
    f = (lambda x: f"{x:.{nd}f}") if isinstance(m, float) and not float(m).is_integer() else (lambda x: f"{x:g}")
    s = f"{f(m)}{unit}"
    if rng and rng[0] != rng[1]:
        s += f" ({f(rng[0])}–{f(rng[1])})"
    return s


def lat(rows, p):
    vals = [r["latency_ms"][p] for r in rows if r["latency_ms"].get(p) is not None]
    return (statistics.median(vals), (min(vals), max(vals)) if len(vals) > 1 else None) if vals else (None, None)


def tables(runs):
    lines = ["# Results", ""]
    any_run = next(iter(runs.values()))[0]
    lines += [f"Kubernetes {any_run['kubernetes']} · Argo Rollouts {any_run['argo_rollouts']} · {any_run['k6']} · "
              f"{any_run['rate']} req/s constant load · {any_run['replicas']} replicas · "
              f"medians across repeats (range in brackets)", ""]
    lines += ["## Healthy release (v1 → v2)", "",
              "| Strategy | Runs | Failed requests | Error budget burned | p99 latency | Time to full rollout | Peak extra pods | Extra pod-seconds |",
              "|---|---|---|---|---|---|---|---|"]
    healthy = {}
    for s in ORDER:
        rows = runs.get((s, "v2"))
        if not rows:
            continue
        row = {k: med(rows, k) for k in ["requests_failed", "error_budget_burned_pct", "time_to_full_rollout_s",
                                         "peak_extra_pods", "extra_pod_seconds"]}
        row["p99"] = lat(rows, "p99")
        healthy[s] = {k: v[0] for k, v in row.items()}
        lines.append(f"| {LABEL[s]} | {len(rows)} | {fmt(*row['requests_failed'])} | {fmt(*row['error_budget_burned_pct'], ' %', 3)} | "
                     f"{fmt(*row['p99'], ' ms')} | {fmt(*row['time_to_full_rollout_s'], ' s')} | {fmt(*row['peak_extra_pods'])} | "
                     f"{fmt(*row['extra_pod_seconds'])} |")
    lines += ["", "## Broken release (v1 → v3-bad: passes health checks, fails part of real traffic)", "",
              "| Strategy | Runs | Requests served by bad version | Blast radius | Failed requests | Time to detect | Time to recover | Human needed |",
              "|---|---|---|---|---|---|---|---|"]
    broken = {}
    for s in ORDER:
        rows = runs.get((s, "v3-bad"))
        if not rows:
            continue
        row = {k: med(rows, k) for k in ["blast_radius_requests", "blast_radius_pct", "requests_failed",
                                         "time_to_detect_s", "time_to_recover_s"]}
        broken[s] = {k: v[0] for k, v in row.items()}
        lines.append(f"| {LABEL[s]} | {len(rows)} | {fmt(*row['blast_radius_requests'])} | {fmt(*row['blast_radius_pct'], ' %', 2)} | "
                     f"{fmt(*row['requests_failed'])} | {fmt(*row['time_to_detect_s'], ' s')} | {fmt(*row['time_to_recover_s'], ' s')} | no |")
    lines += ["", "Definitions: see `analysis/analyze.py`. Raw data: `results/raw/<strategy>/<version>/run-N/`.", ""]
    (OUT / "summary.md").write_text("\n".join(lines))
    readme = ROOT / "README.md"
    if readme.exists():  # keep the README's results section in sync
        txt = readme.read_text()
        a, b = "<!-- RESULTS:START -->", "<!-- RESULTS:END -->"
        if a in txt and b in txt:
            body = "\n".join(l for l in lines[2:] if not l.startswith("Definitions"))
            txt = txt.split(a)[0] + a + "\n" + body.replace("## ", "### ") + "\n" + b + txt.split(b)[1]
            readme.write_text(txt)
    (OUT / "summary.json").write_text(json.dumps({"healthy": healthy, "broken": broken}, indent=2) + "\n")
    print("\n".join(lines))
    return healthy, broken


def timeline(run_dir: Path):
    rows = list(csv.DictReader((run_dir / "timeline.csv").open()))
    return [{k: int(v) for k, v in r.items()} for r in rows]


def events(run_dir: Path):
    ev = {}
    lines = (run_dir / "events.jsonl").read_text().splitlines()
    t0 = next(json.loads(x)["t"] for x in lines if '"release_start"' in x)
    for x in lines:
        e = json.loads(x)
        ev.setdefault(e["event"], e["t"] - t0)
    return ev


def charts(runs, healthy, broken):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed - skipping charts (pip install matplotlib)")
        return
    CHARTS.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "axes.spines.top": False,
                         "axes.spines.right": False, "axes.edgecolor": "#4A5568", "axes.titleweight": "bold",
                         "axes.titlesize": 11, "figure.dpi": 150})

    # 1. hero: success rate per second during the BROKEN release, one panel per strategy
    strategies = [s for s in ["rolling-production", "bluegreen", "canary"] if (s, "v3-bad") in runs]
    if strategies:
        fig, axes = plt.subplots(1, len(strategies), figsize=(4.2 * len(strategies), 3.4), sharey=True)
        axes = [axes] if len(strategies) == 1 else axes
        for ax, s in zip(axes, strategies):
            run = runs[(s, "v3-bad")][0]["_dir"]
            tl = [r for r in timeline(run) if -20 <= r["second"] <= 150]
            xs = [r["second"] for r in tl]
            ok = [100 * r["ok"] / r["total"] if r["total"] else 100 for r in tl]
            bad = [100 * r["v3-bad"] / r["total"] if r["total"] else 0 for r in tl]
            ax.fill_between(xs, bad, color=RED, alpha=0.18, step="mid", label="traffic on bad version")
            ax.step(xs, ok, where="mid", color=COLOR[s], lw=1.8, label="successful requests")
            ev = events(run)
            ax.axvline(0, color=GREY, ls="--", lw=1)
            if "detected" in ev:
                ax.axvline(ev["detected"], color=NAVY, ls=":", lw=1.2)
                ax.text(ev["detected"] + 2, 8, "auto-detected", fontsize=8, color=NAVY)
            ax.set_title(LABEL[s])
            ax.set_xlabel("seconds since release")
            ax.set_ylim(0, 105)
        axes[0].set_ylabel("% of requests per second")
        axes[0].legend(loc="lower left", fontsize=8, frameon=False)
        fig.suptitle("Shipping a broken release: what users experienced", fontweight="bold", color=NAVY)
        fig.tight_layout()
        fig.savefig(CHARTS / "hero_broken_release.png")
        plt.close(fig)

    # 2. failed requests during a HEALTHY release
    if healthy:
        ss = [s for s in ORDER if s in healthy]
        fig, ax = plt.subplots(figsize=(7.5, 3.6))
        vals = [healthy[s]["requests_failed"] or 0 for s in ss]
        bars = ax.bar([LABEL[s] for s in ss], vals, color=[COLOR[s] for s in ss])
        ax.bar_label(bars, fmt="%g", padding=3)
        ax.set_ylabel("failed requests (median)")
        ax.set_title("Failed requests during a HEALTHY release")
        plt.setp(ax.get_xticklabels(), rotation=12, ha="right")
        fig.tight_layout()
        fig.savefig(CHARTS / "healthy_release_failures.png")
        plt.close(fig)

    # 3. bad-release impact
    if broken:
        ss = [s for s in ORDER if s in broken]
        fig, ax = plt.subplots(figsize=(7, 3.6))
        x = range(len(ss))
        a = [broken[s]["blast_radius_requests"] or 0 for s in ss]
        b = [broken[s]["requests_failed"] or 0 for s in ss]
        b1 = ax.bar([i - 0.2 for i in x], a, 0.4, color=AMBER, label="requests served by bad version")
        b2 = ax.bar([i + 0.2 for i in x], b, 0.4, color=RED, label="failed requests")
        ax.bar_label(b1, fmt="%g", padding=2, fontsize=8)
        ax.bar_label(b2, fmt="%g", padding=2, fontsize=8)
        ax.set_xticks(list(x), [LABEL[s] for s in ss])
        ax.set_title("Blast radius of a BROKEN release")
        ax.legend(frameon=False, fontsize=8)
        fig.tight_layout()
        fig.savefig(CHARTS / "broken_release_impact.png")
        plt.close(fig)

    # 4. traffic shift per version (healthy canary and blue-green)
    for s in ["canary", "bluegreen", "rolling-production"]:
        if (s, "v2") not in runs:
            continue
        run = runs[(s, "v2")][0]["_dir"]
        tl = [r for r in timeline(run) if -10 <= r["second"] <= 160]
        xs = [r["second"] for r in tl]
        tot = [max(1, r["total"]) for r in tl]
        v1 = [100 * r["v1"] / t for r, t in zip(tl, tot)]
        v2 = [100 * r["v2"] / t for r, t in zip(tl, tot)]
        fig, ax = plt.subplots(figsize=(7.5, 3.2))
        ax.stackplot(xs, v1, v2, colors=[GREY, COLOR[s]], labels=["v1 (old)", "v2 (new)"], step="mid", alpha=0.9)
        ax.set_ylim(0, 100)
        ax.set_xlabel("seconds since release")
        ax.set_ylabel("% of traffic")
        ax.set_title(f"{LABEL[s]}: how traffic moved to the new version")
        ax.legend(loc="center left", frameon=False, fontsize=8)
        fig.tight_layout()
        fig.savefig(CHARTS / f"traffic_shift_{s}.png")
        plt.close(fig)
    print(f"charts written to {CHARTS}")


if __name__ == "__main__":
    data = load()
    if not data:
        raise SystemExit("no runs found under results/raw")
    h, b = tables(data)
    charts(data, h, b)
