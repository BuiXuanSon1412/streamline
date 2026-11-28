import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-secret-key-not-used-anywhere-else-0123456789")
os.environ.setdefault("POSTGRES_PASSWORD", "dev-only-postgres-password")
# Fixed values, whatever .env says, so assertions are predictable.
os.environ["INTERNAL_SECRET"] = "test-internal-secret"
os.environ["RELAY_PASSWORD"] = "test-relay-password"
os.environ["CONTROL_API_PASSWORD"] = "test-control-password"
os.environ["STREAM_RECONNECT_GRACE_SECONDS"] = "30"

from .base import *  # noqa: E402, F403

DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost"]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
