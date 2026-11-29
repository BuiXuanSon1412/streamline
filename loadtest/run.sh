#!/bin/sh
# Load test scenarios against the bench stack (see `make seed`, `make loadtest`).
# usage: run.sh fanout|rooms|lag|heartbeat|reads|history|golive|video|all
# BENCH is the compose command of the bench stack, set by the Makefile.
set -eu
cd "$(dirname "$0")/.."
: "${BENCH:?run this through make loadtest}"
OUT=loadtest/out
mkdir -p "$OUT"
BENCH_USER="$(id -u):$(id -g)"
export BENCH_USER

compose() { eval "$BENCH \"\$@\""; }
manage() { compose exec -T api python manage.py "$@"; }
k6() { compose --profile bench run --rm -T --no-deps k6 "$@"; }

prepare() {
	users=$(manage shell -v 0 -c "from streamline.accounts.models import User; print(User.objects.count())")
	[ "$users" -gt 1000 ] || { echo "no data: run 'make seed' first" >&2; exit 2; }
	channels=$(manage shell -v 0 -c "from streamline.channels.models import Channel; print(Channel.objects.count())")
	manage bench tokens --count 256 >"$OUT/tokens.json"
	manage bench history-range >"$OUT/history.json"
}

# What the containers used, sampled once in the middle of a run.
usage_after() {
	sleep "$1"
	docker stats --no-stream --format '{{.Name}} cpu={{.CPUPerc}} mem={{.MemUsage}}' |
		grep streamline-bench | sed 's/^streamline-bench-/USAGE /; s/ \/ [^ ]*$//' | sort | tr '\n' ';'
	echo
}

# chat NAME CHANNELS SUBS RATE [FIRST_CHANNEL]
chat() {
	run="r$(date +%s%N)"
	log="$OUT/$run.log"
	manage bench tokens --count 256 >"$OUT/tokens.json" # Tokens last five minutes.
	total=$(($2 * $3))
	connect=$((total / 100 + 8))
	duration=${DURATION:-30}
	usage_after $((connect + 10 + duration / 2 + 3)) >"$OUT/usage.txt" &
	sampler=$!
	k6 run --quiet --log-format raw --console-output "/out/$run.log" \
		-e RUN="$run" -e CHANNELS="$2" -e SUBS="$3" -e RATE="$4" -e FIRST_CHANNEL="${5:-2}" \
		-e CONNECT="$connect" -e DURATION="$duration" /scripts/chat.js |
		grep RESULT | tee "$OUT/last.txt"
	wait "$sampler"
	cat "$OUT/usage.txt"
	# Every accepted message stored exactly once; samples saw the same order, no holes.
	manage bench check-chat "$run" <"$log"
}

repeat() {
	n=0
	while [ "$n" -lt "${REPEAT:-3}" ]; do
		"$@"
		n=$((n + 1))
	done
}

# Ramp the sockets in one room until p95 delivery latency passes one second.
fanout() {
	for sockets in ${STEPS:-100 250 500 1000 1500 2000 3000 4000}; do
		echo "== fanout: $sockets sockets, ${RATE:-5} msg/s"
		chat fanout 1 "$sockets" "${RATE:-5}"
		p95=$(sed -n 's/.* p95=\([0-9]*\).*/\1/p' "$OUT/last.txt")
		[ "$p95" -le 1000 ] || [ -n "${NO_STOP:-}" ] || break
	done
}

rooms() {
	echo "== rooms: 200 rooms of 5, 0.2 msg/s each"
	repeat chat rooms 200 5 0.2 1001
}

lag() {
	echo "== write-behind: 50 rooms, ${LAG_RATE:-4} msg/s each"
	manage bench lag --seconds "${LAG_SECONDS:-55}" >"$OUT/lag.txt" &
	lag_sampler=$!
	chat lag 50 1 "${LAG_RATE:-4}" 2001
	wait "$lag_sampler"
	cat "$OUT/lag.txt"
}

http_load() {
	manage bench tokens --count 256 >"$OUT/tokens.json"
	usage_after 30 >"$OUT/usage.txt" &
	sampler=$!
	k6 run --quiet -e SCENARIO="$1" -e VUS="${VUS:-16}" -e RPS="${RPS:-0}" \
		-e CHANNEL_COUNT="$channels" /scripts/http.js |
		grep RESULT
	wait "$sampler"
	cat "$OUT/usage.txt"
}

heartbeat() { echo "== heartbeat (VUS=${VUS:-16} RPS=${RPS:-0})"; repeat http_load heartbeat; }
reads() { echo "== discovery and channel pages"; repeat http_load reads; }
history() { echo "== chat history"; repeat http_load history; }

golive() {
	for chunk in ${CHUNKS:-500 1000 5000 10000}; do
		echo "== go-live fan-out, chunk size $chunk"
		NOTIFY_CHUNK_SIZE=$chunk compose up -d --wait worker >/dev/null 2>&1
		printf "chunk=%s " "$chunk"
		manage bench golive --repeat "${REPEAT:-3}"
	done
	compose up -d --wait worker >/dev/null 2>&1
}

video() {
	echo "== video: one relayed test stream"
	key=$(manage seed_demo)
	DEMO_STREAM_KEY="$key" compose --profile demo up -d demo-broadcaster >/dev/null 2>&1
	until compose exec -T api python -c \
		"import urllib.request as u; u.urlopen('http://mediamtx:8888/live/demo/index.m3u8', timeout=3)" \
		>/dev/null 2>&1; do sleep 2; done
	sleep 10
	# CPU time of each ffmpeg process over 60 s: the relay copies, the broadcaster encodes.
	for service in mediamtx demo-broadcaster; do
		compose exec -T "$service" sh -c '
			pid=$(pidof ffmpeg | cut -d" " -f1); hz=$(getconf CLK_TCK)
			ticks() { awk "{print \$14 + \$15}" /proc/$pid/stat; }
			a=$(ticks); sleep 60; b=$(ticks)
			awk "BEGIN {printf \"RESULT $0 ffmpeg cpu=%.1f%% of one core\\n\", ($b - $a) / $hz / 60 * 100}"
		' "$service"
	done
	for viewers in ${VIEWERS:-10 50 100 200 400}; do
		usage_after 35 >"$OUT/usage.txt" &
		sampler=$!
		k6 run --quiet -e VIEWERS="$viewers" /scripts/hls.js | grep RESULT | tee "$OUT/last.txt"
		wait "$sampler"
		cat "$OUT/usage.txt"
		grep -q ' late=0.00% errors=0.00%' "$OUT/last.txt" || [ -n "${NO_STOP:-}" ] || break
	done
	compose --profile demo rm -sf demo-broadcaster >/dev/null 2>&1
}

case "${1:-}" in
fanout | rooms | lag | heartbeat | reads | history | golive) prepare && "$1" ;;
video) video ;;
all) prepare && fanout && rooms && lag && heartbeat && reads && history && golive && video ;;
*) sed -n '2,4p' "$0" >&2; exit 2 ;;
esac
