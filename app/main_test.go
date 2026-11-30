package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func testServer(failure float64, rnd float64) *server {
	s := newServer(config{version: "v9", pod: "pod-a", failureRate: failure})
	s.rnd = func() float64 { return rnd }
	return s
}

func get(t *testing.T, h http.Handler, path string) *httptest.ResponseRecorder {
	t.Helper()
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, path, nil))
	return rec
}

func TestRootReportsVersion(t *testing.T) {
	rec := get(t, testServer(0, 0.5).routes(), "/")
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200", rec.Code)
	}
	var body map[string]string
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatal(err)
	}
	if body["version"] != "v9" || body["pod"] != "pod-a" {
		t.Fatalf("body = %v", body)
	}
	if rec.Header().Get("X-App-Version") != "v9" {
		t.Fatal("missing X-App-Version header")
	}
}

func TestFailureRateReturns500WithVersion(t *testing.T) {
	rec := get(t, testServer(0.3, 0.1).routes(), "/") // 0.1 < 0.3 -> fail
	if rec.Code != http.StatusInternalServerError {
		t.Fatalf("status = %d, want 500", rec.Code)
	}
	if !strings.Contains(rec.Body.String(), `"version":"v9"`) {
		t.Fatal("a failed response must still say which version served it")
	}
	rec = get(t, testServer(0.3, 0.9).routes(), "/") // 0.9 >= 0.3 -> ok
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200", rec.Code)
	}
}

func TestReadinessFollowsFlag(t *testing.T) {
	s := testServer(0, 0)
	h := s.routes()
	if get(t, h, "/ready").Code != http.StatusServiceUnavailable {
		t.Fatal("not ready before start")
	}
	s.ready.Store(true)
	if get(t, h, "/ready").Code != http.StatusOK {
		t.Fatal("ready after start")
	}
	if get(t, h, "/health").Code != http.StatusOK {
		t.Fatal("liveness must not depend on readiness")
	}
}

func TestMetricsExposition(t *testing.T) {
	s := testServer(0, 0)
	h := s.routes()
	get(t, h, "/")
	get(t, h, "/")
	out := get(t, h, "/metrics").Body.String()
	for _, want := range []string{
		`release_lab_requests_total{version="v9",code="200"} 2`,
		`release_lab_request_duration_seconds_count{version="v9"} 2`,
		`release_lab_ready{version="v9"} 0`,
	} {
		if !strings.Contains(out, want) {
			t.Errorf("metrics missing %q\n%s", want, out)
		}
	}
}
