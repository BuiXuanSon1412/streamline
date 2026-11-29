// HLS viewers: each follows the live playlist like a player and downloads each new
// segment once. A segment that takes longer to fetch than to play counts as late.
import http from 'k6/http';
import { sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';

const num = (name, fallback) => Number(__ENV[name] || fallback);
const VIEWERS = num('VIEWERS', 10);
const DURATION = num('DURATION', 45);
const BASE = `${__ENV.BASE_URL || 'http://caddy:8080'}/hls/live/${__ENV.CHANNEL || 'demo'}/`;

const segmentTime = new Trend('segment_ms', true);
const late = new Rate('late');
const errors = new Rate('errors');
const bytes = new Counter('segment_bytes');

export const options = {
  scenarios: {
    viewers: {
      executor: 'ramping-vus', startVUs: 0, gracefulRampDown: '0s',
      stages: [{ duration: '10s', target: VIEWERS }, { duration: `${DURATION}s`, target: VIEWERS }],
    },
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)'],
};

const lines = (body) => body.split('\n').map((line) => line.trim()).filter(Boolean);
// Resolve a playlist entry against the playlist's own URL.
const join = (base, uri) => (uri.startsWith('/')
  ? base.replace(/^(https?:\/\/[^/]+).*/, '$1') + uri
  : base.replace(/\?.*$/, '').replace(/[^/]*$/, '') + uri);

let media;
const seen = new Set();

export default function () {
  if (!media) {
    const master = http.get(`${BASE}index.m3u8`, { tags: { name: 'master' } });
    errors.add(master.status !== 200);
    if (master.status !== 200) return sleep(1);
    const variant = lines(master.body).find((line) => !line.startsWith('#'));
    media = join(master.url, variant);
  }
  const playlist = http.get(media, { tags: { name: 'playlist' } });
  errors.add(playlist.status !== 200);
  if (playlist.status !== 200) {
    media = undefined;
    return sleep(1);
  }
  const rows = lines(playlist.body);
  const durations = [];
  const segments = [];
  rows.forEach((line, i) => {
    if (!line.startsWith('#EXTINF:')) return;
    durations.push(parseFloat(line.slice(8)));
    segments.push(rows.slice(i + 1).find((next) => !next.startsWith('#')));
  });
  // Start at the live edge, then fetch whatever is new.
  const from = seen.size ? 0 : Math.max(0, segments.length - 2);
  for (let i = from; i < segments.length; i++) {
    if (seen.has(segments[i])) continue;
    const response = http.get(join(media, segments[i]), {
      responseType: 'binary', tags: { name: 'segment' },
    });
    errors.add(response.status !== 200);
    if (response.status !== 200) continue;
    segmentTime.add(response.timings.duration);
    late.add(response.timings.duration > durations[i] * 1000);
    bytes.add(response.body.byteLength);
  }
  segments.forEach((segment) => seen.add(segment));
  sleep((durations[durations.length - 1] || 2) / 2);
}

export function handleSummary(data) {
  const v = (name, key) => (data.metrics[name] ? data.metrics[name].values[key] : 0);
  const mbit = (v('segment_bytes', 'count') * 8) / 1e6 / (DURATION + 10);
  return {
    stdout: `RESULT viewers=${VIEWERS} segments=${v('late', 'passes') + v('late', 'fails')}`
      + ` rps=${v('http_reqs', 'rate').toFixed(0)} segment_p50=${v('segment_ms', 'med').toFixed(0)}`
      + ` p95=${v('segment_ms', 'p(95)').toFixed(0)} p99=${v('segment_ms', 'p(99)').toFixed(0)}`
      + ` late=${(100 * v('late', 'rate')).toFixed(2)}%`
      + ` errors=${(100 * v('errors', 'rate')).toFixed(2)}% mbit_per_s=${mbit.toFixed(1)}\n`,
  };
}
