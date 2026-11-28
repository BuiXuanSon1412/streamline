COMPOSE := docker compose
UV_IMAGE := ghcr.io/astral-sh/uv:0.13.10-python3.14-trixie-slim
AS_ME := --user $(shell id -u):$(shell id -g)
TOOLS := $(COMPOSE) run --rm --build $(AS_ME) tools

.PHONY: env up down logs ps test lint format migrations lock broadcast verify e2e seed demo loadtest

# Create .env, or add variables it is missing. Existing values are never changed.
env:
	@sh docker/env-sync.sh

up: env
	$(COMPOSE) up -d --build --wait

down: env
	$(COMPOSE) --profile dev --profile tools down --remove-orphans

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

verify seed demo loadtest:
	@echo "'make $@' is not implemented yet; see PROGRESS.md" >&2; exit 1
