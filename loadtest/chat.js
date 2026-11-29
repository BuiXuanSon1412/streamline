// Chat load: SUBS anonymous subscribers in each of CHANNELS rooms, one sender per room
// sending RATE messages per second. Latency is send to receive; both ends run in this
// process, so they share a clock. Also writes what check-chat needs to the console log.
import { WebSocket } from 'k6/websockets';
import { Counter, Trend } from 'k6/metrics';
import exec from 'k6/execution';

const num = (name, fallback) => Number(__ENV[name] || fallback);
const RUN = __ENV.RUN;
const CHANNELS = num('CHANNELS', 1);
const FIRST = num('FIRST_CHANNEL', 2);
const SUBS = num('SUBS', 100);
const RATE = num('RATE', 5);
const WARMUP = num('WARMUP', 10);
const DURATION = num('DURATION', 30);
const DRAIN = num('DRAIN', 10);
const TOTAL = CHANNELS * SUBS;
const CONNECT = num('CONNECT', Math.max(5, Math.ceil(TOTAL / 100) + 3));
const SAMPLES = Math.min(num('SAMPLES', 5), TOTAL);
const VUS = Math.min(num('VUS', 10), TOTAL);
const URL = __ENV.WS_URL || 'ws://caddy:8080/ws/chat';
const tokens = JSON.parse(open('/out/tokens.json'));

const latency = new Trend('delivery_ms', true);
const delivered = new Counter('delivered');
const sent = new Counter('sent_measured');
const ready = new Counter('ready');
const failures = new Counter('failures');

const END = CONNECT + WARMUP + DURATION + DRAIN;
export const options = {
  scenarios: {
    subscribers: {
      executor: 'per-vu-iterations', exec: 'subscribe', vus: VUS, iterations: 1,
      maxDuration: `${END + 60}s`,
    },
    senders: {
      executor: 'per-vu-iterations', exec: 'send', vus: 1, iterations: 1,
      startTime: `${CONNECT}s`, maxDuration: `${WARMUP + DURATION + DRAIN + 60}s`,
    },
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
};

const slugOf = (room) => `load-${FIRST + room}`;
// `end` is in ms since the test began.
const msUntil = (end) => Math.max(0, end - exec.instance.currentTestRunDuration);

function subscriber(index) {
  const slug = slugOf(index % CHANNELS);
  const ids = index < SAMPLES ? [] : null;
  const ws = new WebSocket(`${URL}/${slug}/`);
  let done = false;
  ws.onopen = () => ws.send(JSON.stringify({ type: 'ping' }));
  ws.onmessage = (event) => {
    const frame = JSON.parse(event.data);
    if (frame.type === 'notice' && frame.code === 'pong') ready.add(1);
    if (frame.type !== 'msg') return;
    const [run, , at, phase] = frame.text.split(' ');
    if (run !== RUN) return;
    if (ids) ids.push(frame.id);
    if (phase === 'm') {
      latency.add(Date.now() - Number(at));
      delivered.add(1);
    }
  };
  ws.onerror = () => {};
  let closed = false;
  ws.onclose = () => {
    if (closed) return;
    closed = true;
    if (!done) failures.add(1);
    if (ids) console.log(`SAMPLE ${slug} ${ids.join(' ')}`);
  };
  setTimeout(() => { done = true; ws.close(); }, msUntil(END * 1000));
}

export function subscribe() {
  // Connections are opened evenly over the first CONNECT - 3 seconds.
  const spacing = ((CONNECT - 3) * 1000) / TOTAL;
  // iterationInTest is 0..VUS-1 here; VU ids are shared with the sender scenario.
  for (let i = exec.scenario.iterationInTest; i < TOTAL; i += VUS) {
    setTimeout(() => subscriber(i), i * spacing);
  }
}

export function send() {
  const stopAt = (CONNECT + WARMUP + DURATION) * 1000;
  const measureFrom = (CONNECT + WARMUP) * 1000;
  let rejected = 0;
  let open = 0;
  for (let room = 0; room < CHANNELS; room++) {
    const slug = slugOf(room);
    const ws = new WebSocket(`${URL}/${slug}/`);
    let count = 0;
    let timer;
    let done = false;
    ws.onopen = () => ws.send(JSON.stringify({ type: 'auth', token: tokens[room] }));
    ws.onmessage = (event) => {
      const frame = JSON.parse(event.data);
      if (frame.type === 'error') {
        rejected += 1;
        failures.add(1);
        console.warn(`error frame: ${frame.code}`);
      }
      if (frame.type !== 'notice' || frame.code !== 'authenticated') return;
      // Spread the rooms over one interval so they do not all send at once.
      setTimeout(() => {
        timer = setInterval(() => {
          const now = exec.instance.currentTestRunDuration;
          if (now >= stopAt) return clearInterval(timer);
          const phase = now >= measureFrom ? 'm' : 'w';
          count += 1;
          if (phase === 'm') sent.add(1);
          ws.send(JSON.stringify({
            type: 'msg', text: `${RUN} ${slug}.${count} ${Date.now()} ${phase}`,
          }));
        }, 1000 / RATE);
      }, (room / CHANNELS) * (1000 / RATE));
    };
    ws.onerror = () => {};
    ws.onclose = () => {
      if (!done) failures.add(1);
      clearInterval(timer);
      console.log(`SENT ${slug} ${count}`);
      open -= 1;
      if (open === 0) console.log(`REJECTED ${rejected}`);
    };
    open += 1;
    setTimeout(() => { done = true; ws.close(); }, msUntil(END * 1000));
  }
}

export function handleSummary(data) {
  const value = (name, key) => (data.metrics[name] ? data.metrics[name].values[key] : 0);
  const expected = value('sent_measured', 'count') * SUBS;
  const ratio = expected ? (100 * value('delivered', 'count')) / expected : 0;
  const ms = (key) => Math.round(value('delivery_ms', key) || 0);
  const line = `RESULT sockets=${TOTAL} ready=${value('ready', 'count')} rooms=${CHANNELS}`
    + ` msg_per_s=${(value('sent_measured', 'count') / DURATION).toFixed(0)}`
    + ` deliveries_per_s=${(value('delivered', 'count') / DURATION).toFixed(0)}`
    + ` p50=${ms('med')} p95=${ms('p(95)')} p99=${ms('p(99)')} max=${ms('max')}`
    + ` delivered=${ratio.toFixed(2)}% failures=${value('failures', 'count')}\n`;
  return { stdout: line };
}
