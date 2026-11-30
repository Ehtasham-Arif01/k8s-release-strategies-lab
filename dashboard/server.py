#!/usr/bin/env python3
"""Live dashboard: sends traffic through the ingress and shows what the cluster is doing.

    python3 dashboard/server.py        then open http://localhost:8090
"""
import json
import os
import subprocess
import threading
import time
from collections import deque
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROFILE = os.environ.get("PROFILE", "release-lab")
NS = "release-lab"
HOST_HEADER = "release-lab.local"
PORT = int(os.environ.get("PORT", "8090"))
PAGE = (Path(__file__).parent / "index.html").read_bytes()
RESULTS = Path(__file__).resolve().parent.parent / "results" / "raw"

state = {"ok": False, "error": "starting"}
lock = threading.Lock()
history = deque(maxlen=5000)  # recent requests, so a page reload keeps the chart
marks = deque(maxlen=500)     # chart annotations: resets and release starts


def run(*args):
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    return (out.stdout, None) if out.returncode == 0 else (None, out.stderr.strip())


def kubectl_json(*args):
    out, _ = run("kubectl", "--context", PROFILE, "-n", NS, *args, "-o", "json")
    try:
        return json.loads(out) if out else None
    except json.JSONDecodeError:
        return None


def ingress_url():
    if os.environ.get("INGRESS_URL"):
        return os.environ["INGRESS_URL"].rstrip("/")
    out, err = run("minikube", "-p", PROFILE, "ip")
    if not out:
        raise SystemExit(f"cannot find the cluster (minikube -p {PROFILE} ip): {err}")
    return f"http://{out.strip()}"


def tag(image):
    return image.rsplit(":", 1)[-1] if ":" in image else image


def pod_info(p, roles):
    meta, spec, status = p["metadata"], p["spec"], p.get("status", {})
    cs = (status.get("containerStatuses") or [{}])[0]
    labels = meta.get("labels", {})
    h = labels.get("rollouts-pod-template-hash") or labels.get("pod-template-hash", "")
    if meta.get("deletionTimestamp"):
        st = "terminating"
    elif cs.get("ready"):
        st = "ready"
    else:
        st = "starting"
    return {
        "name": meta["name"],
        "version": tag(spec["containers"][0]["image"]),
        "hash": h,
        "role": roles.get(h, ""),
        "status": st,
        "restarts": cs.get("restartCount", 0),
        "created": meta.get("creationTimestamp", ""),
    }


def collect():
    pods = (kubectl_json("get", "pods", "-l", "app=release-lab") or {}).get("items", [])
    rollout = kubectl_json("get", "rollout", "release-lab")
    deploy = kubectl_json("get", "deployment", "release-lab")
    events = (kubectl_json("get", "events") or {}).get("items", [])
    runs = (kubectl_json("get", "analysisrun") or {}).get("items", [])

    info = {"ok": True, "kind": None, "strategy": None, "phase": None, "message": "",
            "target": None, "weight": None, "step": None, "steps": None, "analysis": None}
    roles = {}
    if rollout:
        s, st = rollout["spec"], rollout.get("status", {})
        info["kind"] = "Rollout"
        info["target"] = tag(s["template"]["spec"]["containers"][0]["image"])
        info["phase"] = st.get("phase")
        info["message"] = st.get("message", "")
        info["aborted"] = bool(st.get("abort"))
        if "canary" in s["strategy"]:
            info["strategy"] = "canary"
            steps = s["strategy"]["canary"].get("steps", [])
            info["steps"] = len(steps)
            info["step"] = st.get("currentStepIndex")
            w = ((st.get("canary") or {}).get("weights") or {}).get("canary", {}).get("weight")
            info["weight"] = w
            if st.get("stableRS"):
                roles[st["stableRS"]] = "stable"
            cur = st.get("currentPodHash")
            if cur and cur != st.get("stableRS"):
                roles[cur] = "canary"
        else:
            info["strategy"] = "bluegreen"
            bg = st.get("blueGreen") or {}
            if bg.get("previewSelector"):
                roles[bg["previewSelector"]] = "preview"
            if bg.get("activeSelector"):
                roles[bg["activeSelector"]] = "active"
    elif deploy:
        s, st = deploy["spec"], deploy.get("status", {})
        info["kind"] = "Deployment"
        info["strategy"] = "rolling"
        info["target"] = tag(s["template"]["spec"]["containers"][0]["image"])
        ru = (s.get("strategy") or {}).get("rollingUpdate") or {}
        info["maxSurge"], info["maxUnavailable"] = ru.get("maxSurge"), ru.get("maxUnavailable")
        info["updated"] = st.get("updatedReplicas", 0)
        info["replicas"] = s.get("replicas")
        done = (st.get("updatedReplicas") == s.get("replicas") == st.get("availableReplicas")
                and st.get("replicas") == s.get("replicas"))
        info["phase"] = "Healthy" if done else "Progressing"

    pl = [pod_info(p, roles) for p in pods]
    if info["strategy"] == "rolling":
        for p in pl:
            p["role"] = "new" if p["version"] == info["target"] else "old"
    pl.sort(key=lambda p: (p["created"], p["name"]))
    info["pods"] = pl

    if runs:
        runs.sort(key=lambda r: r["metadata"].get("creationTimestamp", ""))
        r = runs[-1]
        info["analysis"] = {"name": r["metadata"]["name"], "phase": r.get("status", {}).get("phase")}

    def ts(e):
        return e.get("lastTimestamp") or e.get("eventTime") or e["metadata"].get("creationTimestamp") or ""

    events.sort(key=ts)
    info["events"] = [{"time": ts(e), "type": e.get("type"), "reason": e.get("reason"),
                       "object": f'{e["involvedObject"]["kind"]}/{e["involvedObject"]["name"]}',
                       "message": e.get("message", "")} for e in events[-12:]][::-1]
    info["updated_at"] = time.time()
    return info


def annotate(s, prev):
    now = int(time.time() * 1000)
    ready = [p for p in s.get("pods", []) if p["status"] == "ready"]
    if s.get("ok") and not ready:
        marks.append({"t": now, "kind": "reset"})
    target = s.get("target")
    if prev and target and prev.get("target") and target != prev["target"] and ready:
        label = f"rollback to {target}" if target == "v1" else f"release {target}"
        marks.append({"t": now, "kind": "release", "label": f'{label} ({s.get("strategy")})'})


def scorecard():
    rows = []
    for f in RESULTS.glob("*/*/run-*/summary.json"):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        rows.append({
            "finished": int(f.stat().st_mtime * 1000), "strategy": d.get("strategy"), "version": d.get("version"),
            "requests": d.get("requests_total"), "failed": d.get("requests_failed"),
            "bad": d.get("blast_radius_requests"), "bad_pct": d.get("blast_radius_pct"),
            "detect": d.get("time_to_detect_s"), "recover": d.get("time_to_recover_s"),
            "rollout": d.get("rollout_complete_s"), "extra_pods": d.get("peak_extra_pods"),
            "p99": (d.get("latency_ms") or {}).get("p99"),
        })
    rows.sort(key=lambda r: r["finished"], reverse=True)
    return rows


def poll():
    global state
    prev = None
    while True:
        try:
            s = collect()
        except Exception as exc:  # keep the dashboard alive whatever the cluster does
            s = {"ok": False, "error": str(exc)}
        annotate(s, prev)
        if s.get("ok"):
            prev = s
        with lock:
            state = s
        time.sleep(1)


def hit(url):
    req = urllib.request.Request(url + "/", headers={"Host": HOST_HEADER})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            code, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, body = e.code, e.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        code, body = 0, b""
    ms = round((time.perf_counter() - t0) * 1000, 1)
    try:
        data = json.loads(body)
    except ValueError:
        data = {}
    h = {"t": int(time.time() * 1000), "code": code, "version": data.get("version"), "pod": data.get("pod"), "ms": ms}
    history.append(h)
    return h


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send(200, PAGE, "text/html; charset=utf-8")
        elif self.path == "/hit":
            self.send(200, json.dumps(hit(self.server.ingress)).encode(), "application/json")
        elif self.path == "/history":
            cutoff = (time.time() - 125) * 1000
            body = json.dumps({"hits": [h for h in list(history) if h["t"] > cutoff],
                               "marks": [m for m in list(marks) if m["t"] > cutoff]}).encode()
            self.send(200, body, "application/json")
        elif self.path == "/scorecard":
            self.send(200, json.dumps(scorecard()).encode(), "application/json")
        elif self.path == "/state":
            cutoff = (time.time() - 125) * 1000
            with lock:
                body = json.dumps({**state, "marks": [m for m in list(marks) if m["t"] > cutoff]}).encode()
            self.send(200, body, "application/json")
        else:
            self.send(404, b"not found", "text/plain")

    def log_message(self, *_):
        pass


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    srv.ingress = ingress_url()
    threading.Thread(target=poll, daemon=True).start()
    print(f"dashboard: http://localhost:{PORT}  (traffic -> {srv.ingress}, Host: {HOST_HEADER})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
