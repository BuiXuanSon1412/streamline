#!/bin/sh
# MediaMTX runs this when a publisher goes away. If it gets lost, the reconciler
# notices the missing path anyway.
set -eu

wget -q -T 5 -O /dev/null \
	--header "X-Internal-Secret: ${INTERNAL_SECRET}" \
	--header "Content-Type: application/json" \
	--post-data "{\"source_id\":\"${MTX_SOURCE_ID}\"}" \
	"${API_URL}/internal/media/not-ready"
