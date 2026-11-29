# Deploying to one server

What this sets up: the same containers as local development on one Linux server, behind Caddy
with automatic HTTPS, with settings that refuse development secrets.

**Status:** the server side has been rehearsed on one machine (a locally issued certificate on
`localhost`): deploy, test channel, HTTPS pages, HLS and `wss` chat in a browser, a second
deployment, backup and restore. **It has not been run on a public server.** A certificate from a
public authority, the image registry and the GitHub Actions deploy job are untested.

## What you need

- A Linux server with Docker Engine and the Compose plugin (2.24.4 or newer), and `sh` and `tar`.
- A domain name with an A (and, if used, AAAA) record pointing at the server.
- Open ports: **80/tcp and 443/tcp** (certificate issuance and the site), 443/udp (HTTP/3,
  optional), **1935/tcp** (RTMP ingest), and SSH. Docker publishes ports past `ufw` and similar,
  so use the provider's firewall to restrict anything.
- A user for deployments who can run `docker`. That is as powerful as root.

## 1. Prepare the server

Create the directory (`streamline` in the user's home unless you choose another) and put a `.env`
in it, based on [`docker/server.env.example`](../docker/server.env.example):

```sh
mkdir -p ~/streamline && cd ~/streamline
# create .env here, then:
chmod 600 .env
openssl rand -hex 32     # once for each secret
```

`SITE_ADDRESS` is the bare domain, for example `live.example.org`. Do not reuse the development
`.env`: deployment stops if any value starts with `dev-only`.

## 2. Configure GitHub

Create a key only for deployments (`ssh-keygen -t ed25519 -f deploy_key -N ''`) and add
`deploy_key.pub` to the user's `~/.ssh/authorized_keys` on the server.

In the repository, under Settings, Secrets and variables, Actions:

| Kind | Name | Value |
|---|---|---|
| Secret | `DEPLOY_HOST` | Server address |
| Secret | `DEPLOY_USER` | User name |
| Secret | `DEPLOY_SSH_KEY` | Contents of `deploy_key` |
| Secret | `DEPLOY_KNOWN_HOSTS` | Output of `ssh-keyscan <server address>`, after checking the fingerprint against the server's |
| Variable | `DEPLOY_ENABLED` | `true` |
| Variable | `DEPLOY_PATH` | Only if the directory is not `streamline` |

## 3. Deploy

Push to `main`. The workflow (`.github/workflows/ci.yml`) lints, tests, builds the image, pushes
it to `ghcr.io`, copies the compose files, `docker/` and `web/` to the server and runs
`docker/deploy.sh` there. Migrations run before the new application starts. Until
`DEPLOY_ENABLED` is `true` the deploy job is skipped and the rest still runs.

The end-to-end test is not run on every push. Start it from the Actions tab: `ci`, "Run
workflow".

To keep a test stream on the channel `demo`, once, on the server:

```sh
cd ~/streamline && sh docker/deploy.sh test-channel
```

It creates a channel owned by an account with no password, and a new stream key that is never
printed. It refuses if somebody has registered the name `demo`. It costs some CPU and, for every
viewer, bandwidth. Stop it with `sh docker/deploy.sh compose stop demo-broadcaster`.

## Check it

```sh
curl https://<domain>/readyz        # {"status": "ok", ...}
curl -I http://<domain>/            # 308 to https
```

Then open the site, register, and watch the test channel while chatting from a second browser.

## Operate

All commands run in the deployment directory.

| Task | Command |
|---|---|
| State | `sh docker/deploy.sh compose ps` |
| Logs | `sh docker/deploy.sh compose logs -f api worker` |
| Roll back | `APP_IMAGE=ghcr.io/<owner>/<repo>:<older commit> sh docker/deploy.sh` |
| Back up the database | `sh docker/deploy.sh compose exec -T postgres pg_dump -U streamline -Fc streamline > backup.dump` |
| Restore | see below |

```sh
sh docker/deploy.sh compose stop api worker beat
sh docker/deploy.sh compose exec -T postgres \
  pg_restore -U streamline -d streamline --clean --if-exists --single-transaction < backup.dump
sh docker/deploy.sh
```

Rolling back changes the code, not the database: a migration is not undone. An older image needs
registry access if the server no longer has it (`docker login ghcr.io`).

## Limits to know before going public

- **RTMP is not encrypted.** The stream key and video can be read on the broadcaster's network
  path. HTTPS covers the website, playback and chat only.
- Anyone can register and stream. There is no email check, no admin interface and no way to
  remove content other than channel chat moderation and the database.
- No CDN and one server: viewers are limited by its bandwidth.
- Backups are manual. Nothing alerts you when something is down.
