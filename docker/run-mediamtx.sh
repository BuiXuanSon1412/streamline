#!/bin/sh
# MediaMTX logs path names, so every line goes through the redaction filter.
set -eu -o pipefail
/mediamtx /mediamtx.yml 2>&1 | awk -f /scripts/redact.awk
