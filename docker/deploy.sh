#!/bin/sh
# Run on the server, from the deployment directory (see docs/DEPLOY.md).
#   APP_IMAGE=ghcr.io/<owner>/<repo>:<commit> sh docker/deploy.sh   start or update
#   sh docker/deploy.sh test-channel          keep a test broadcast on channel "demo"
#   sh docker/deploy.sh compose <args>        any docker compose command
set -eu
cd "$(dirname "$0")/.."

die() {
	echo "deploy: $*" >&2
	exit 1
}

[ -f .env ] || die ".env is missing; see docs/DEPLOY.md"
# Names only: the values must not reach the log.
weak=$(grep -E '^[A-Z_]+=dev-only' .env | cut -d= -f1 | tr '\n' ' ' || true)
[ -z "$weak" ] || die "development values in .env: $weak"

# Remember the image, so that later commands need not be told again.
if [ -z "${APP_IMAGE:-}" ]; then
	[ -f .app-image ] || die "set APP_IMAGE for the first deployment"
	APP_IMAGE=$(cat .app-image)
fi
export APP_IMAGE

# Recreate the proxy and media server when their mounted files change.
CADDY_CONFIG=$(cat docker/Caddyfile.prod docker/routes.caddy | cksum | cut -d' ' -f1)
MEDIA_CONFIG=$(cat docker/mediamtx.yml docker/*.sh docker/redact.awk | cksum | cut -d' ' -f1)
export CADDY_CONFIG MEDIA_CONFIG

compose() {
	docker compose -f compose.yaml -f compose.prod.yaml "$@"
}

case "${1:-up}" in
up)
	compose up -d --no-build --wait
	echo "$APP_IMAGE" >.app-image
	compose ps
	;;
test-channel)
	# The new key goes through the environment: it is never shown or put in arguments.
	key=$(compose exec -T api python manage.py seed_demo --test-channel)
	DEMO_STREAM_KEY="$key" compose --profile demo up -d --no-build demo-broadcaster
	;;
compose)
	shift
	compose "$@"
	;;
*)
	die "unknown command: $1"
	;;
esac
