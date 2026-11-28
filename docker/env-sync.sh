#!/bin/sh
# Create .env from .env.example, or append variables that the example has gained
# since .env was created. Existing lines are never changed or printed.
set -eu
cd "$(dirname "$0")/.."

[ -f .env ] || cp .env.example .env

grep -E '^[A-Z_]+=' .env.example | while IFS= read -r line; do
	name=${line%%=*}
	if ! grep -q "^${name}=" .env; then
		printf '%s\n' "$line" >>.env
		echo "added ${name} to .env"
	fi
done
