#!/bin/sh
# MediaMTX runs this when a publisher's stream becomes available: report it to the
# application, then relay ingest/<key> to live/<slug> without re-encoding.
set -eu

response=$(wget -q -T 5 -O - \
	--header "X-Internal-Secret: ${INTERNAL_SECRET}" \
	--header "Content-Type: application/json" \
	--post-data "{\"path\":\"${MTX_PATH}\",\"source_id\":\"${MTX_SOURCE_ID}\"}" \
	"${API_URL}/internal/media/ready")
relay_path=$(printf '%s' "$response" |
	sed -n 's/.*"relay_path": *"\(live\/[a-z0-9-]*\)".*/\1/p')
if [ -z "$relay_path" ]; then
	echo "relay: the application returned no target" >&2
	exit 1
fi

credentials="user=relay&pass=${RELAY_PASSWORD}"
exec ffmpeg -hide_banner -loglevel error -nostats \
	-i "rtmp://127.0.0.1:1935/${MTX_PATH}?${credentials}" \
	-c copy -f flv "rtmp://127.0.0.1:1935/${relay_path}?${credentials}"
