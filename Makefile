COMPOSE := docker compose
UV_IMAGE := ghcr.io/astral-sh/uv:0.13.10-python3.14-trixie-slim
AS_ME := --user $(shell id -u):$(shell id -g)
TOOLS := $(COMPOSE) run --rm --build $(AS_ME) tools

# The proxy and media server read their mounted files only at start. A checksum in a
# label makes `up` recreate them when the files change.
export CADDY_CONFIG := $(shell cat docker/Caddyfile docker/routes.caddy | cksum | cut -d' ' -f1)
export MEDIA_CONFIG := $(shell cat docker/mediamtx.yml docker/*.sh docker/redact.awk | cksum | cut -d' ' -f1)

# The load tests have their own compose project, volumes and ports.
BENCH := WEB_PORT=8090 RTMP_PORT=1945 $(COMPOSE) -p streamline-bench -f compose.yaml -f compose.bench.yaml

.PHONY: env up down logs ps test lint format migrations lock broadcast verify e2e seed demo loadtest bench-up bench-down

# Create .env, or add variables it is missing. Existing values are never changed.
env:
	@sh docker/env-sync.sh

up: env
	$(COMPOSE) up -d --build --wait

down: env
	$(COMPOSE) --profile dev --profile tools --profile demo down --remove-orphans

logs: env
	$(COMPOSE) logs -f --tail=100

ps: env
	$(COMPOSE) ps

test: env
	$(TOOLS) pytest $(ARGS)

lint: env
	$(TOOLS) sh -c "ruff check . && ruff format --check ."

format: env
	$(TOOLS) sh -c "ruff check --fix . && ruff format ."

migrations: env
	$(TOOLS) python manage.py makemigrations

lock:
	docker run --rm $(AS_ME) -e HOME=/tmp -v "$(CURDIR):/app" -w /app $(UV_IMAGE) uv lock

# The key reaches the container through the environment, not through docker's arguments.
broadcast: env
	@test -n "$(STREAM_KEY)" || { echo "usage: make broadcast STREAM_KEY=<key>"; exit 2; }
	@STREAM_KEY="$(STREAM_KEY)" $(COMPOSE) --profile dev run --rm broadcaster

e2e: up
	sh e2e/run.sh

# One after the other, also under `make -j`.
verify:
	$(MAKE) lint
	$(MAKE) test
	$(MAKE) e2e

# The new key goes through the environment: it is never shown or put in arguments.
demo: up
	@key=$$($(COMPOSE) exec -T api python manage.py seed_demo) && \
		DEMO_STREAM_KEY="$$key" $(COMPOSE) --profile demo up -d demo-broadcaster
	@. ./.env; echo "Demo is live: http://localhost:$${WEB_PORT:-8080}/#/c/demo"
	@echo "Log in as demo or demo-viewer; the password is DEMO_PASSWORD in .env"

bench-up: env
	$(BENCH) up -d --build --wait

# About 1M users, 100k channels, 10M follows, 10M chat messages. SEED_ARGS overrides.
seed: bench-up
	$(BENCH) exec -T api python manage.py seed_scale $(SEED_ARGS)

# SCENARIO: fanout rooms lag heartbeat reads history golive video all
loadtest: bench-up
	BENCH="$(BENCH)" sh loadtest/run.sh $(or $(SCENARIO),all)

# Removes the load test containers and their data.
bench-down: env
	$(BENCH) --profile bench --profile demo down -v --remove-orphans
