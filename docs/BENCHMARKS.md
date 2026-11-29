# Benchmarks

Measured on 2026-11-29. These numbers describe one laptop running everything, load generator
included. They show what each change did on that machine; they are not capacity figures for a
server.

## Setup

**Hardware:** Intel Core i7-7500U (2 cores, 4 threads, 2.7 GHz), 7.6 GiB RAM, Linux 6.1.0-54,
Docker 29.9.2. The machine was not dedicated: a desktop session (browser, editor, chat client)
and a few idle containers were running, and swap was full throughout.

**Software under test:** the compose stack with two uvicorn processes, one Celery worker with
concurrency 2, and default PostgreSQL settings (`shared_buffers` 128 MB). Load comes from k6
2.4.0 in the same compose network, through Caddy.

**Data:** `make seed` loads, with `COPY`:

| Table | Rows |
|---|---|
| Users | 1,000,000 |
| Channels | 100,000 (the first 1,000 live) |
| Follows | 10,000,000 (100,000 on channel `load-1`) |
| Chat messages | 10,000,000 (2,000,000 on `load-1`, the rest over 999 channels) |

The database is 5.0 GB. Messages were limited to 10 million because the disk had under 20 GB
free. The big tables are loaded without their secondary indexes and foreign
keys, which are rebuilt afterwards.

**Load test settings** (`compose.bench.yaml`): request throttles off and per-client limits
lifted, because all load comes from one address and a few accounts. The production request path
therefore does slightly more work than what is measured here.

**Method:** HTTP scenarios run a 10 s warm-up, then 30 s measured with 16 concurrent clients
(closed loop), three times. Chat scenarios connect all sockets, warm up for 10 s, then measure
30 s; latency is from send to receive, both ends in k6, on one clock.

**Variance:** the same code and data differed by up to about 30% between windows hours apart.
Compare runs made back to back; where a table compares runs made at different times, it says so.

**Commands:**

```sh
make seed
make loadtest SCENARIO=fanout     # also: rooms lag heartbeat reads history golive video
make bench-down                   # remove the load test data
```

## Checks after the load

After every chat run, `manage.py bench check-chat` waits for the writer and verifies:

- every accepted message is in PostgreSQL exactly once;
- five sampled subscribers received, in order and without holes, exactly the stored messages
  between their first and last.

It passed in every run reported here. In overloaded runs some subscribers were disconnected by
the test before the last messages reached them ("delivered" below 100%); those messages were
stored. After every go-live run there were no duplicate notifications, including after running
the whole fan-out a second time.

## Bugs the load tests found

These were in the code before this work, and no unit or end-to-end test had shown them.

1. **A mass disconnect leaked chat group members.** The channel layer's Redis pool holds 100
   connections and raises beyond that. Sockets closing together failed to leave their group and
   stayed in it for 24 hours, so every later message was also sent to them. One run logged 3,201
   `MaxConnectionsError`s. Calls are now limited to 50 at a time per process; afterwards: no
   errors, no members left.
2. **The chat writer re-read whole streams.** Once a channel had more than 1,000 messages, each
   one-second pass read the newest 1,000 back to decide where to trim (16 ms per channel). At 200
   messages/s over 50 such channels the worker used 154% CPU and write-behind lag more than
   doubled. It now reads only what it removes: 36–46% CPU, lag as before.
3. **The chat writer visited every channel that had ever chatted,** every second. With 251
   channels and nobody chatting, the worker used about 34% of a core and Redis served 900–2,300
   operations/s. It now visits only channels with something to write: usually under 1% and under
   50 operations/s (with brief spikes from the viewer count task).

Bug 1 also distorted the first fan-out baseline (each run left dead members for the next), so
the comparison in change 1 was measured again with the bug fixed.

## 1. Chat fan-out: group send or one subscription per process

- **group:** the channel layer's group send, one copy through Redis per socket.
- **pubsub:** one Redis pub/sub subscription per API process, which hands each message to its
  own sockets (`CHAT_FANOUT`, now the default).

One room, 5 messages/s, `make loadtest SCENARIO=fanout` with `CHAT_FANOUT=group` or `pubsub`.
Latency in ms.

| Sockets | Deliveries/s | group p50 / p95 / p99 | pubsub p50 / p95 / p99 |
|---|---|---|---|
| 500 | 2,500 | 118 / 211 / 255 | 34 / 107 / 144 |
| 625 | 3,100 | 153 / 319 / 417 | |
| 750 | 3,750 | 231 / 715 / 885; 233 / 844 / 989; 284 / 711 / 898; 191 / 532 / 658 | 52 / 135 / 167 |
| 875 | 4,350 | 4,730 / 9,497 / 9,754 | 57 / 128 / 143 |
| 1,000 | 4,950 | 6,430 / 8,007 / 8,420 | 69 / 145 / 177 |
| 2,000 | 9,900 | | 99 / 209 / 301; 91 / 195 / 251 |
| 2,500 | 12,400 | | 100 / 222 / 308; 209 / 823 / 1,288 |
| 3,000 | 14,600 | | 126 / 282 / 424 |
| 4,000 | 18,700 | | 219 / 975 / 1,222 |
| 5,000 | 16,200 | | 1,231 / 2,964 / 3,695 |

No connection failures or error frames in any row.

**p95 delivery latency passes one second between 750 and 875 sockets with group send, and between
4,000 and 5,000 with per-process subscriptions.**

- One group run of 750 sockets, made straight after an overloaded 1,000-socket run, gave a p95 of
  12.9 s and delivered 89%. It is left out of the table.
- The upper pubsub figure is a limit of this machine as a whole: at 4,000 sockets and above, k6
  used more CPU than the API (1.4–1.6 cores) and at 5,000 it sent only about 3 messages/s instead
  of 5.
- With pubsub, every process receives every room's messages. That is cheap with two processes;
  with many processes it would need a channel per room.

200 rooms of 5 sockets, 0.2 messages/s each (`SCENARIO=rooms`), three runs each, back to back:

| | p50 | p95 | p99 |
|---|---|---|---|
| group | 56, 50, 57 | 766, 429, 492 | 1,445, 608, 715 |
| pubsub | 29, 24, 25 | 214, 202, 217 | 315, 636, 395 |
| pubsub, with connection pooling (change 5) | 12, 13, 11 | 43, 53, 46 | 70, 86, 90 |

## 2. Heartbeats

`make loadtest SCENARIO=heartbeat`: half anonymous, half signed in, over 1,000 live channels.

Before: two database queries (three when signed in, to load the user) and up to four Redis round
trips. After: no database query (the token is checked by its signature, Redis knows which
channels are live) and two Redis round trips: one lookup, one script.

| | Requests/s | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|
| Before | 79, 77, 77 | 197, 201, 200 | 296, 304, 307 | 344, 371, 390 | 0%, 0%, 0.04% (one 502) |
| After | 209, 234, 241 | 72, 63, 63 | 172, 112, 107 | 234, 156, 136 | 0% |

About three times the throughput. PostgreSQL went from about 150% CPU during the run to under
20%. The cost: a deactivated account still counts as a viewer until its token expires (at most
five minutes). "Before" was measured some hours earlier than "after".

## 3. Chat history index

The candidate was an index on `(channel_id, stream_id DESC)` for keyset pagination. The primary
key is already `(channel_id, stream_id)`, and PostgreSQL can scan it backwards.

`manage.py bench explain` (the application's own query, 50 messages), index step only:

| Query | Before: primary key, backward | After: new index |
|---|---|---|
| `load-1`, newest | 0.06 ms, 8 buffers | 0.51 ms, 8 buffers |
| `load-1`, middle | 1.48 ms, 10 buffers | 1.85 ms, 10 buffers |
| `load-500`, newest | 0.22 ms, 52 buffers | 7.71 ms, 53 buffers |
| `load-500`, middle | 6.07 ms, 51 buffers | 6.89 ms, 51 buffers |

The whole query took about 20 ms either way, most of it fetching the 50 authors by primary key.

`make loadtest SCENARIO=history`, same code, back to back:

| | Requests/s | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|
| With the index | 49, 48, 49 | 302, 322, 310 | 534, 521, 544 | 680, 628, 711 | 0% |
| Without | 49, 53, 61 | 315, 273, 253 | 497, 546, 452 | 606, 1159, 596 | 0% |
| Without, again | 49, 45, 45 | 312, 318, 335 | 578, 613, 577 | 713, 1358, 799 | 0% |

**No gain, so the index was not added.** It would have cost 567 MB and a write per message.
(These runs fell in a slow window: the baseline hours earlier gave 66 requests/s.)

## 4. Notification chunk size

`make loadtest SCENARIO=golive`: one channel with 100,000 followers goes live; time until all
100,000 notifications exist. Three runs per size.

| Followers per task | Seconds | Median | Notifications/s |
|---|---|---|---|
| 500 | 27.7, 30.0, 28.9 | 28.9 | 3,500 |
| 1,000 (before) | 26.3, 17.9, 23.8 | 23.8 | 4,200 |
| 2,000 | 17.4, 15.8, 20.9 | 17.4 | 5,700 |
| 5,000 | 20.9, 16.9, 18.9 | 18.9 | 5,300 |
| 10,000 | 23.7, 15.0, 15.8 | 15.8 | 6,300 |
| 20,000 | 17.6, 16.1, 17.1 | 17.1 | 5,900 |

Back to back: **1,000: 22.8 s (4,400/s); 5,000: 15.6 s (6,400/s).** The default is now 5,000.
From 2,000 upwards the differences are within the noise, and a smaller chunk means less to redo
when a worker dies.

An earlier set, made in a quieter window, was faster throughout and had the same shape: 500:
23.6 s, 1,000: 18.5 s, 5,000: 13.7 s, 10,000: 12.5 s.

## 5. Database connection pooling

The baseline showed REST throughput of 65–80 requests/s with all cores busy. Each request opened
a new PostgreSQL connection: 16.8 ms per query (8 ms of it API CPU, mostly SCRAM password
hashing) against 0.9 ms on a reused one. Each API process now keeps a pool of 10
(`API_DB_POOL_SIZE`).

`SCENARIO=reads` (half `GET /streams?limit=24`, half a random channel page of 100,000) and
`SCENARIO=history`, back to back, three runs each:

| | Pool | Requests/s | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|---|
| Discovery | off | 69, 68, 68 | 237, 239, 249 | 405, 429, 415 | 541, 509, 488 | 0% |
| Discovery | 10 | 163, 164, 163 | 97, 97, 96 | 143, 139, 152 | 199, 189, 191 | 0% |
| Channel page | off | 69, 68, 68 | 236, 232, 234 | 386, 405, 402 | 538, 475, 476 | 0% |
| Channel page | 10 | 163, 164, 163 | 90, 91, 90 | 133, 131, 144 | 178, 177, 177 | 0% |
| History | off | 64, 64, 65 | 243, 239, 235 | 379, 384, 368 | 445, 470, 438 | 0% |
| History | 10 | 159, 156, 156 | 97, 98, 98 | 145, 146, 148 | 171, 179, 194 | 0% |

Requests/s for discovery and channel page is the whole mixed run. The worker still opens a
connection per task.

After a PostgreSQL restart the next requests succeeded; with PostgreSQL stopped, `/readyz`
answered 503 (after the pool's wait, since shortened to 5 s).

## Write-behind lag

`make loadtest SCENARIO=lag`: 50 rooms, 200 messages/s in total. Lag is the age of the oldest
message not yet in PostgreSQL, sampled four times a second. The writer runs once a second, which
sets the figure.

| | Lag p50 | p95 | p99 | Delivery p95 (same runs) |
|---|---|---|---|---|
| Baseline | 667, 714, 684 | 1,011, 1,096, 1,043 | 1,321, 1,334, 1,152 | 3,996, 2,324, 1,905 |
| Final | 718, 746, 732 | 1,044, 978, 1,038 | 1,265, 1,050, 1,200 | 82, 57, 57 |

All 200 messages/s were delivered and stored. Delivery latency at this rate fell from seconds to
tens of milliseconds.

## Video

One test stream (640×360, 30 fps, about 660 kbit/s), `make loadtest SCENARIO=video`.

**CPU per stream**, over 60 s: the relay (ffmpeg, copy) used **2.1% of one core**. The test
broadcaster, which encodes the stream, used 42%; with a real encoder that cost is on the
streamer's machine.

**HLS viewers**: each k6 viewer follows the playlist and downloads every new segment. "Late"
means a segment took longer to download than to play.

| Viewers | Requests/s | Segment p50 / p95 / p99 (ms) | Late | Errors | Mbit/s |
|---|---|---|---|---|---|
| 10 | 27 | 3 / 6 / 9 | 0% | 0% | 7 |
| 50 | 138 | 3 / 9 / 17 | 0% | 0% | 37 |
| 100 | 275 | 3 / 17 / 32 | 0% | 0% | 75 |
| 200 | 540 | 6 / 39 / 64 | 0% | 0% | 149 |
| 400 | 1,070 | 9 / 69 / 139 | 0% | 0% | 297 |
| 800 | 1,469 | 80 / 1,315 / 1,999 | 11.4% | 0.5% | 558 |

**400 viewers were sustained, 800 were not** (Caddy used 2.3 cores). This is traffic inside one
machine. Real viewers are limited first by the uplink: 100 viewers of this small stream already
need about 75 Mbit/s, and a 720p stream several times that.

## Not covered

- Everything shares four threads, so each result includes contention with the load generator.
- No run lasted longer than about a minute; nothing is known about hours of load.
- One API container. Behaviour across several hosts was not measured.
- The Celery worker's own database connections were not pooled or measured separately.
