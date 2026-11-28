"""Stream keys are random secrets; only their SHA-256 digest is stored.

A fast hash is enough because the input has 256 bits of entropy, and it lets the
media server's auth callback find the channel with one indexed lookup.
"""

import hashlib
import secrets


def generate_stream_key() -> str:
    # URL-safe characters only: the key is a path segment and the log redaction relies on it.
    return f"sk_{secrets.token_urlsafe(32)}"


def hash_stream_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()
