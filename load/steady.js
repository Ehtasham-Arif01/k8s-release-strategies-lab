// Constant-rate load for the whole experiment. Every request records the HTTP status and
// WHICH VERSION answered it, so the analysis can see exactly when traffic moved between
// releases and how many requests a bad release touched.
//
//   TARGET    base URL of the ingress, e.g. http://192.168.49.2
//   HOST      Host header routed by the ingress (default release-lab.local)
//   RATE      requests per second (default 50)
//   DURATION  test length (default 600s; the runner stops k6 early with SIGINT)
import http from 'k6/http';
import { Counter, Trend } from 'k6/metrics';

const outcome = new Counter('lab_requests');
const latency = new Trend('lab_latency', true);

const RATE = parseInt(__ENV.RATE || '50', 10);

export const options = {
  discardResponseBodies: false,
  scenarios: {
    steady: {
      executor: 'constant-arrival-rate',
      rate: RATE,
      timeUnit: '1s',
      duration: __ENV.DURATION || '600s',
      preAllocatedVUs: Math.max(20, RATE),
      maxVUs: RATE * 6,
      gracefulStop: '5s',
    },
  },
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
};

export default function () {
  const res = http.get(`${__ENV.TARGET}/`, {
    headers: { Host: __ENV.HOST || 'release-lab.local' },
    timeout: '3s',
    tags: { name: 'root' },
  });
  let ver = 'none'; // no answer from any version (connection error / timeout)
  if (res.status !== 0) {
    ver = res.headers['X-App-Version'] || 'unknown';
  }
  const tags = { ver, code: String(res.status) };
  outcome.add(1, tags);
  latency.add(res.timings.duration, tags);
}
