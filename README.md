# Streamline

Live streaming with a Twitch-style architecture at small scale. It is not Twitch.

A creator broadcasts with OBS (or the built-in test broadcaster), viewers watch in a browser,
chat in real time, follow channels and are notified when a followed channel goes live.

Video transport (RTMP ingest, HLS packaging) is done by [MediaMTX](https://mediamtx.org) and
ffmpeg, which are third-party. What this project builds is the control plane and the real-time
systems around the video: accounts, stream lifecycle, viewer counts, follows and notifications,
discovery, chat and moderation.

| Twitch component | In Streamline |
|---|---|
| Global ingest points of presence | One MediaMTX instance accepting RTMP |
| Large transcoding farm | ffmpeg relay, pass-through (no transcoding) |
| CDN | None. HLS is served from one server, so viewers are limited by its bandwidth |
| Chat system with huge fan-out | Built here: WebSocket chat, moderation, durable history |
| Follows, notifications, viewer counts, discovery | Built here |
| VOD, clips, subscriptions, payments | Not built |

## Run it

Needs Docker with Compose, and `make`. Nothing else is installed on the host.

```sh
make demo      # starts everything, creates demo accounts, keeps a test channel live
```

Open <http://localhost:8080>. Log in as `demo` (the streamer) or `demo-viewer`; the password is
`DEMO_PASSWORD` in `.env`, which `make` creates from `.env.example`. The values there are for
local use only.

```sh
make up        # start without the demo
make down      # stop (data is kept in Docker volumes)
```

## Try each feature

| Feature | How |
|---|---|
| Register, create a channel | "Register", then "My channel". The stream key is shown once |
| Go live | `make broadcast STREAM_KEY=<key>`, or OBS (below) |
| Watch | "Live", then pick a channel. Viewer counts update every few seconds |
| Follow and be notified | Follow a channel with a second account; it is notified at the next new broadcast |
| Chat | Open the channel in two browsers. Reading needs no account |
| Moderate | As the owner: buttons on each message, and the "Moderation" panel under the chat |
| New stream key | "My channel", "Generate a new stream key". A running broadcast is disconnected |
| API | Documentation at <http://localhost:8080/api/docs/> |

A broadcast that drops and returns within 30 seconds stays the same session.

## OBS

Settings, Stream: service **Custom**, server `rtmp://localhost:1935/ingest`, stream key: yours.
Settings, Output: H.264 video, AAC audio, keyframe interval 2 s. Only the ffmpeg test
broadcaster has been tested; OBS itself has not.

## Architecture

```mermaid
flowchart LR
    obs[OBS / ffmpeg] -- RTMP --> mtx[MediaMTX]
    mtx -- "relay (ffmpeg): ingest/key to live/channel" --> mtx
    browser[Browser] -- "HTTP, WebSocket, HLS" --> caddy[Caddy]
    caddy -- "/api, /ws" --> api["API (Django, ASGI)"]
    caddy -- "/hls/live" --> mtx
    mtx -- "auth and lifecycle hooks (internal)" --> api
    api -- "control API (internal)" --> mtx
    api --> pg[(PostgreSQL)]
    api --> redis[(Redis)]
    beat[Celery beat] --> redis
    worker[Celery worker] --> redis
    worker --> pg
    worker -- reconcile --> mtx
```

- **Stream keys** are secrets: only a hash is stored. The media server asks the API to allow each
  publisher, and the stream is relayed to a public path named after the channel.
- **Sessions** follow media server hooks; a periodic reconciler repairs missed ones.
- **Chat:** a message is checked, appended to a Redis stream (its id is the message id), fanned
  out to every API process, and written to PostgreSQL shortly after by the worker. Reconnecting
  clients resume from the last id they saw. A client that cannot keep up is disconnected.
- **PostgreSQL is the source of truth.** Presence and ranking in Redis are rebuilt from
  heartbeats. Chat messages exist only in Redis (append-only persistence on) for about a second
  before they are written.

## Performance

Measured on one laptop that also ran the load generator, so read these as comparisons, not
capacity. Details, commands and what changed are in [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

- Chat: p95 delivery under 300 ms with 3,000 sockets in one room at 5 messages/s; it passed one
  second between 4,000 and 5,000.
- REST: about 160 requests/s for discovery, channel pages and chat history; 230 for heartbeats.
- Video: 400 simulated viewers of a 660 kbit/s stream kept up inside the machine, 800 did not.

```sh
make seed                          # separate load test stack with about 21 million rows
make loadtest SCENARIO=fanout      # rooms lag heartbeat reads history golive video all
make bench-down                    # remove it and its data
```

The load test stack has its own volumes and ports (8090, 1945) and lifted limits. It needs about
6 GB of disk and, to give steady numbers, a few GB of free memory.

## Security notes

- Only the proxy (8080) and RTMP ingest (1935) are published. `/internal/*` is blocked at the
  proxy and also needs a shared secret.
- Chat text is stored as sent and always rendered as text; a content security policy forbids
  inline and third-party scripts.
- Limits per client address: request rate, chat connections, anonymous viewers per channel.
  Per account: 20 chat messages per 30 seconds.
- **RTMP is plain text**, so the stream key can be read on the network path. Keys are also visible
  in process arguments and, for the demo, in container settings, to anyone with Docker access on
  the host.
- The local setup has no TLS. The deployment setup serves the site, playback and chat over HTTPS.

## Deploy

[docs/DEPLOY.md](docs/DEPLOY.md) describes a one-server deployment with HTTPS and a GitHub
Actions pipeline. It has been rehearsed locally, **not run on a public server**.

## Development

Everything runs in containers.

| Command | Does |
|---|---|
| `make verify` | Lint, unit tests and the end-to-end test (about 3 minutes) |
| `make test ARGS="tests/test_chat.py -k slow"` | Some of the tests |
| `make lint`, `make format` | ruff |
| `make migrations`, `make lock` | Django migrations, dependency lock |
| `make logs`, `make ps` | What is running |

The end-to-end test (`e2e/`) uses the running stack: it broadcasts, watches through the proxy,
chats, moderates, drops and resumes the stream, rotates the key and searches the logs for it.

## Troubleshooting

| Problem | Try |
|---|---|
| `port is already allocated` | Set `WEB_PORT` or `RTMP_PORT` in `.env`. With another RTMP port, use it in OBS and `rtmp://localhost:<port>/ingest` |
| `permission denied` talking to Docker | Add your user to the `docker` group and log in again |
| A service stays unhealthy | `make ps`, then `docker compose logs <service>` |
| Channel stays offline | Check the key (rotating replaces it) and `docker compose logs mediamtx api` |
| Live but no picture | Reload after a few seconds; check the codecs are H.264 and AAC |
| Chat says disconnected | `docker compose logs api`; a proxy in front must allow WebSockets |
| `The account 'demo' exists with another password` | The name was registered by hand; `make demo` does not touch it |
| Start from nothing | `make down`, then `docker volume rm streamline_postgres-data streamline_redis-data` (deletes all data) |
