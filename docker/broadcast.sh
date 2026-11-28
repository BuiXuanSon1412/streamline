#!/bin/sh
# Push a low-resolution test pattern with a test tone to the ingest endpoint.
set -eu -o pipefail
if [ -z "${STREAM_KEY:-}" ]; then
	echo "STREAM_KEY is required: make broadcast STREAM_KEY=<key>" >&2
	exit 2
fi
ffmpeg -hide_banner -loglevel warning -nostats -re \
	-f lavfi -i "testsrc2=size=640x360:rate=30" \
	-f lavfi -i "sine=frequency=440:sample_rate=48000" \
	-c:v libx264 -preset veryfast -tune zerolatency -pix_fmt yuv420p \
	-b:v 600k -g 30 -keyint_min 30 \
	-c:a aac -b:a 64k \
	-f flv "${RTMP_BASE_URL:-rtmp://mediamtx:1935}/ingest/${STREAM_KEY}" 2>&1 |
	awk -f /scripts/redact.awk
