# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.14.10-slim-trixie
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.10

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app

FROM base AS builder
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --compile-bytecode

# Test and lint tools. The Makefile mounts the source tree over /app.
FROM builder AS dev
RUN uv sync --locked
COPY . .
USER 10001:10001

FROM base AS runtime
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --no-create-home app
COPY --from=builder /opt/venv /opt/venv
COPY manage.py ./
COPY streamline ./streamline
USER app
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn streamline.config.asgi:application --host 0.0.0.0 --port 8000 --workers ${API_WORKERS:-2} --no-access-log --ws-max-size 16384 --log-config /app/streamline/config/uvicorn-log.json"]
