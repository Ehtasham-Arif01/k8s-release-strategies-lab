// release-lab: a tiny HTTP service used to measure Kubernetes release strategies.
//
// Every response says which version served it, so a load generator can tell exactly
// when traffic moved from one release to the next. Behaviour is configured with
// environment variables so the same binary can play a healthy or a broken release:
//
//	APP_VERSION        version string returned by every response (default "dev")
//	FAILURE_RATE       fraction of "/" requests answered with HTTP 500 (0..1, default 0)
//	EXTRA_LATENCY_MS   extra latency added to every "/" request (default 0)
//	WORK_MS            simulated work per request (default 20)
//	STARTUP_DELAY_MS   time before the server starts listening, like a slow boot (default 0)
//	GRACEFUL_SHUTDOWN  "true": on SIGTERM stop being ready, drain, then exit (default "true")
//	SHUTDOWN_DELAY_MS  how long to keep serving after SIGTERM before draining (default 0)
//	PORT               listen port (default 8080)
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"os"
	"os/signal"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

type config struct {
	version       string
	failureRate   float64
	extraLatency  time.Duration
	work          time.Duration
	startupDelay  time.Duration
	graceful      bool
	shutdownDelay time.Duration
	port          string
	pod           string
}

func loadConfig() config {
	host, _ := os.Hostname()
	return config{
		version:       envStr("APP_VERSION", "dev"),
		failureRate:   envFloat("FAILURE_RATE", 0),
		extraLatency:  envMillis("EXTRA_LATENCY_MS", 0),
		work:          envMillis("WORK_MS", 20),
		startupDelay:  envMillis("STARTUP_DELAY_MS", 0),
		graceful:      envStr("GRACEFUL_SHUTDOWN", "true") == "true",
		shutdownDelay: envMillis("SHUTDOWN_DELAY_MS", 0),
		port:          envStr("PORT", "8080"),
		pod:           envStr("POD_NAME", host),
	}
}

func envStr(k, def string) string {
	if v, ok := os.LookupEnv(k); ok && v != "" {
		return v
	}
	return def
}

func envFloat(k string, def float64) float64 {
	v, err := strconv.ParseFloat(envStr(k, ""), 64)
	if err != nil {
		return def
	}
	return v
}

func envMillis(k string, def int) time.Duration {
	v, err := strconv.Atoi(envStr(k, ""))
	if err != nil {
		v = def
	}
	return time.Duration(v) * time.Millisecond
}

// ---------------------------------------------------------------- metrics (Prometheus text format)

var latencyBuckets = []float64{0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5}

type metrics struct {
	mu       sync.Mutex
	requests map[int]uint64 // status code -> count
	buckets  []uint64
	sum      float64
	count    uint64
}

func newMetrics() *metrics {
	return &metrics{requests: map[int]uint64{}, buckets: make([]uint64, len(latencyBuckets))}
}

func (m *metrics) observe(code int, d time.Duration) {
	s := d.Seconds()
	m.mu.Lock()
	defer m.mu.Unlock()
	m.requests[code]++
	for i, b := range latencyBuckets {
		if s <= b {
			m.buckets[i]++
		}
	}
	m.sum += s
	m.count++
}

func (m *metrics) write(w *strings.Builder, version string, ready bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	fmt.Fprintln(w, "# HELP release_lab_requests_total Requests to / by status code.")
	fmt.Fprintln(w, "# TYPE release_lab_requests_total counter")
	codes := make([]int, 0, len(m.requests))
	for c := range m.requests {
		codes = append(codes, c)
	}
	sort.Ints(codes)
	for _, c := range codes {
		fmt.Fprintf(w, "release_lab_requests_total{version=%q,code=\"%d\"} %d\n", version, c, m.requests[c])
	}
	fmt.Fprintln(w, "# HELP release_lab_request_duration_seconds Latency of / requests.")
	fmt.Fprintln(w, "# TYPE release_lab_request_duration_seconds histogram")
	for i, b := range latencyBuckets {
		fmt.Fprintf(w, "release_lab_request_duration_seconds_bucket{version=%q,le=\"%g\"} %d\n", version, b, m.buckets[i])
	}
	fmt.Fprintf(w, "release_lab_request_duration_seconds_bucket{version=%q,le=\"+Inf\"} %d\n", version, m.count)
	fmt.Fprintf(w, "release_lab_request_duration_seconds_sum{version=%q} %g\n", version, m.sum)
	fmt.Fprintf(w, "release_lab_request_duration_seconds_count{version=%q} %d\n", version, m.count)
	r := 0
	if ready {
		r = 1
	}
	fmt.Fprintln(w, "# HELP release_lab_ready 1 while the instance accepts traffic.")
	fmt.Fprintln(w, "# TYPE release_lab_ready gauge")
	fmt.Fprintf(w, "release_lab_ready{version=%q} %d\n", version, r)
}

// ---------------------------------------------------------------- HTTP

type server struct {
	cfg     config
	ready   atomic.Bool
	metrics *metrics
	rnd     func() float64
}

func newServer(cfg config) *server {
	return &server{cfg: cfg, metrics: newMetrics(), rnd: rand.Float64}
}

func (s *server) routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /{$}", s.handleRoot)
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) { // liveness
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	})
	mux.HandleFunc("GET /ready", func(w http.ResponseWriter, _ *http.Request) { // readiness
		if !s.ready.Load() {
			http.Error(w, "not ready", http.StatusServiceUnavailable)
			return
		}
		_, _ = w.Write([]byte("ready"))
	})
	mux.HandleFunc("GET /metrics", func(w http.ResponseWriter, _ *http.Request) {
		var b strings.Builder
		s.metrics.write(&b, s.cfg.version, s.ready.Load())
		w.Header().Set("Content-Type", "text/plain; version=0.0.4")
		_, _ = w.Write([]byte(b.String()))
	})
	return mux
}

func (s *server) handleRoot(w http.ResponseWriter, _ *http.Request) {
	start := time.Now()
	time.Sleep(s.cfg.work + s.cfg.extraLatency)
	code := http.StatusOK
	body := map[string]string{"version": s.cfg.version, "pod": s.cfg.pod}
	if s.cfg.failureRate > 0 && s.rnd() < s.cfg.failureRate {
		code = http.StatusInternalServerError
		body["error"] = "simulated failure"
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("X-App-Version", s.cfg.version)
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(body)
	s.metrics.observe(code, time.Since(start))
}

func main() {
	cfg := loadConfig()
	log := slog.New(slog.NewJSONHandler(os.Stdout, nil)).With("version", cfg.version, "pod", cfg.pod)

	if cfg.startupDelay > 0 { // a slow boot: nothing listens yet
		log.Info("booting", "delay_ms", cfg.startupDelay.Milliseconds())
		time.Sleep(cfg.startupDelay)
	}

	s := newServer(cfg)
	srv := &http.Server{Addr: ":" + cfg.port, Handler: s.routes(), ReadHeaderTimeout: 5 * time.Second}

	sigs := make(chan os.Signal, 1)
	signal.Notify(sigs, syscall.SIGTERM, syscall.SIGINT)
	done := make(chan struct{})
	go func() {
		<-sigs
		if !cfg.graceful {
			log.Info("SIGTERM: exiting immediately (graceful shutdown disabled)")
			os.Exit(0)
		}
		s.ready.Store(false) // fail readiness first so the endpoint is removed
		log.Info("SIGTERM: not ready, draining", "delay_ms", cfg.shutdownDelay.Milliseconds())
		time.Sleep(cfg.shutdownDelay)
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if err := srv.Shutdown(ctx); err != nil { // waits for in-flight requests
			log.Error("shutdown", "err", err)
		}
		close(done)
	}()

	s.ready.Store(true)
	log.Info("listening", "port", cfg.port, "failure_rate", cfg.failureRate,
		"extra_latency_ms", cfg.extraLatency.Milliseconds(), "graceful", cfg.graceful)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Error("server", "err", err)
		os.Exit(1)
	}
	<-done
	log.Info("stopped cleanly")
}
