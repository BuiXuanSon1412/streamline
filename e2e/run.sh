#!/bin/sh
# End-to-end smoke test against the running compose stack (`make e2e` starts it).
set -eu
cd "$(dirname "$0")/.."

STARTED=$(date +%s)
SLUG="e2e-$STARTED"
BROADCASTER=streamline-e2e-broadcaster

step() {
	# As the calling user, so the mounted sources are readable whatever their mode.
	docker compose --profile tools run --rm -T --no-deps --user "$(id -u):$(id -g)" \
		-e E2E_STREAM_KEY tools python e2e/smoke.py "$@"
}

start_broadcaster() {
	# The key goes through the environment, never into docker's arguments.
	STREAM_KEY="$KEY" docker compose --profile dev run -d --name "$BROADCASTER" broadcaster >/dev/null
}

stop_broadcaster() {
	docker stop "$BROADCASTER" >/dev/null
	if docker logs "$BROADCASTER" 2>&1 | grep -qF -- "$KEY"; then
		echo "  e2e FAILED: the stream key is in the broadcaster output" >&2
		exit 1
	fi
	docker container rm "$BROADCASTER" >/dev/null
}

cleanup() {
	docker container rm --force "$BROADCASTER" >/dev/null 2>&1 || true
	docker compose exec -T api python manage.py shell -v 0 -c \
		"from streamline.accounts.models import User; User.objects.filter(username__in=['$SLUG', '$SLUG-fan']).delete()" ||
		echo "  e2e: could not delete test user $SLUG" >&2
}

docker compose --profile tools build --quiet tools
trap cleanup EXIT

setup=$(step setup "$SLUG")
KEY=${setup%% *}
FAN_PASSWORD=${setup#* }

start_broadcaster
STARTED_AT=$(E2E_STREAM_KEY="$KEY" step live "$SLUG" "$FAN_PASSWORD")

# Write-behind: the worker has copied the chat to Postgres within a few seconds.
stored=0
for _ in 1 2 3 4 5; do
	stored=$(docker compose exec -T api python manage.py shell -v 0 -c \
		"from streamline.chat.models import ChatMessage as M; print(M.objects.filter(channel__slug='$SLUG', deleted=True).count())")
	[ "$stored" = 5 ] && break
	sleep 2
done
if [ "$stored" != 5 ]; then
	echo "  e2e FAILED: expected 5 stored chat messages, found $stored" >&2
	exit 1
fi
echo "  e2e: chat was written to Postgres" >&2

echo "  e2e: dropping the broadcaster and reconnecting within the grace period" >&2
stop_broadcaster
start_broadcaster
step resumed "$SLUG" "$STARTED_AT" "$FAN_PASSWORD"

echo "  e2e: stopping the broadcaster for good" >&2
stop_broadcaster
step ended "$SLUG"

step rotate "$SLUG" "$FAN_PASSWORD"
start_broadcaster
step stays_offline "$SLUG"
stop_broadcaster

matches=$(docker compose logs --no-color 2>&1 | grep -cF -- "$KEY" || true)
if [ "$matches" != 0 ]; then
	echo "  e2e FAILED: the stream key appears in $matches compose log lines" >&2
	exit 1
fi
echo "  e2e: stream key found in no service log" >&2

errors=$(docker compose logs --no-color --since "$STARTED" api worker beat 2>&1 |
	grep -cE '"level": "(ERROR|CRITICAL)"' || true)
if [ "$errors" != 0 ]; then
	echo "  e2e FAILED: $errors error lines in the application logs during this run" >&2
	exit 1
fi
echo "e2e PASSED"
