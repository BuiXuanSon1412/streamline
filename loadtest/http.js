// REST load: SCENARIO is heartbeat, reads or history. A warm-up, then VUS clients in a
// closed loop (or RPS requests per second, if set) for DURATION seconds.
import http from 'k6/http';
import { Counter, Rate, Trend } from 'k6/metrics';

const num = (name, fallback) => Number(__ENV[name] || fallback);
const SCENARIO = __ENV.SCENARIO;
const VUS = num('VUS', 16);
const RPS = num('RPS', 0);
const WARMUP = num('WARMUP', 10);
const DURATION = num('DURATION', 30);
const CHANNEL_COUNT = num('CHANNEL_COUNT', 100000);
const API = `${__ENV.BASE_URL || 'http://caddy:8080'}/api/v1`;
const tokens = JSON.parse(open('/out/tokens.json'));
const ranges = JSON.parse(open('/out/history.json'));

const trends = {};
for (const name of ['heartbeat', 'streams', 'channel', 'history']) {
  trends[name] = new Trend(`${name}_ms`, true);
}
const errors = new Rate('errors');
const requests = new Counter('measured_requests');

const load = (startTime, duration, phase) => (RPS
  ? {
    executor: 'constant-arrival-rate', rate: RPS, timeUnit: '1s', duration: `${duration}s`,
    preAllocatedVUs: VUS, maxVUs: VUS * 8, startTime: `${startTime}s`, env: { PHASE: phase },
  }
  : {
    executor: 'constant-vus', vus: VUS, duration: `${duration}s`, startTime: `${startTime}s`,
    env: { PHASE: phase }, gracefulStop: '5s',
  });

export const options = {
  scenarios: { warmup: load(0, WARMUP, 'warmup'), measured: load(WARMUP + 5, DURATION, 'm') },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
};

const pick = (list) => list[Math.floor(Math.random() * list.length)];
const upTo = (n) => 1 + Math.floor(Math.random() * n);
const json = { 'Content-Type': 'application/json' };

function request() {
  if (SCENARIO === 'heartbeat') {
    // Half the viewers are signed in. The seeded live channels are load-1..1000.
    const url = `${API}/channels/load-${upTo(1000)}/heartbeat`;
    if (Math.random() < 0.5) {
      const headers = { ...json, Authorization: `Bearer ${pick(tokens)}` };
      return ['heartbeat', http.post(url, '{}', { headers, tags: { name: 'heartbeat' } })];
    }
    const body = JSON.stringify({ session_id: `load-viewer-${100000 + upTo(20000)}` });
    return ['heartbeat', http.post(url, body, { headers: json, tags: { name: 'heartbeat' } })];
  }
  if (SCENARIO === 'reads') {
    if (Math.random() < 0.5) {
      return ['streams', http.get(`${API}/streams?limit=24`, { tags: { name: 'streams' } })];
    }
    const url = `${API}/channels/load-${upTo(CHANNEL_COUNT)}`;
    return ['channel', http.get(url, { tags: { name: 'channel' } })];
  }
  const slug = pick(Object.keys(ranges));
  const [first, last] = ranges[slug];
  const before = Math.floor(first + Math.random() * (last - first));
  const url = `${API}/channels/${slug}/chat?before_id=${before}-0&limit=50`;
  return ['history', http.get(url, { tags: { name: 'history' } })];
}

let warned = false;

export default function () {
  const [name, response] = request();
  if (__ENV.PHASE !== 'm') return;
  trends[name].add(response.timings.duration);
  errors.add(response.status !== 200);
  if (response.status !== 200 && !warned) {
    warned = true; // Once per client is enough to see why.
    console.warn(`${name}: HTTP ${response.status} ${response.error || response.body}`);
  }
  requests.add(1);
}

export function handleSummary(data) {
  const total = data.metrics.measured_requests.values.count;
  let out = '';
  for (const name of Object.keys(trends)) {
    const metric = data.metrics[`${name}_ms`];
    if (!metric || !metric.values.max) continue;
    const ms = (key) => metric.values[key].toFixed(1);
    out += `RESULT ${name} rps=${(total / DURATION).toFixed(0)} p50=${ms('med')}`
      + ` p95=${ms('p(95)')} p99=${ms('p(99)')}`
      + ` errors=${(100 * data.metrics.errors.values.rate).toFixed(2)}%\n`;
  }
  return { stdout: out };
}
