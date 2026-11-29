"""Settings shared by every environment."""

from pathlib import Path

from streamline.config.env import env, env_bool, env_list

BASE_DIR = Path(__file__).resolve().parents[3]

SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env_bool("DJANGO_DEBUG")
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "rest_framework",
    "drf_spectacular",
    "streamline.core",
    "streamline.accounts",
    "streamline.channels",
    "streamline.media",
    "streamline.presence",
    "streamline.notifications",
    "streamline.chat",
]

MIDDLEWARE = [
    "streamline.core.middleware.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "streamline.config.urls"
ASGI_APPLICATION = "streamline.config.asgi.application"
TEMPLATES = [
    {"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True},
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB", "streamline"),
        "USER": env("POSTGRES_USER", "streamline"),
        "PASSWORD": env("POSTGRES_PASSWORD"),
        "HOST": env("POSTGRES_HOST", "postgres"),
        "PORT": env("POSTGRES_PORT", "5432"),
        "OPTIONS": {"connect_timeout": 3},
    }
}
# Connections each process keeps open and reuses; 0 opens one per request, which costs
# far more than most queries (password hashing). Set for the API only (compose.yaml).
DB_POOL_SIZE = int(env("DB_POOL_SIZE", "0"))
if DB_POOL_SIZE:
    DATABASES["default"]["OPTIONS"]["pool"] = {
        "min_size": 1,
        "max_size": DB_POOL_SIZE,
        "timeout": 5,  # Seconds a request waits for a free connection.
    }
    # Replace connections that died, for example when Postgres restarted.
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

REDIS_URL = env("REDIS_URL", "redis://redis:6379/0")


def _throttle(name: str, default: str) -> str | None:
    """A rate such as "600/min", or None for "off" (used by the load tests)."""
    rate = env(name, default)
    return None if rate == "off" else rate


REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "streamline.core.errors.exception_handler",
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework_simplejwt.authentication.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": _throttle("THROTTLE_ANON", "600/min"),
        "user": _throttle("THROTTLE_USER", "1200/min"),
        "auth": _throttle("THROTTLE_AUTH", "30/min"),
    },
    # Caddy is the single proxy in front of the API: trust only the address it appends.
    "NUM_PROXIES": 1,
}
SPECTACULAR_SETTINGS = {
    "TITLE": "Streamline API",
    "VERSION": "1",
    "SERVE_INCLUDE_SCHEMA": False,
}

CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL}
}

# "channels" here is the Django Channels library; it is not in INSTALLED_APPS.
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            # The layer blocks on Redis for 5 s at a time, and redis-py's default socket
            # timeout is also 5 s: an idle connection would fail. Allow well over that.
            "hosts": [{"address": REDIS_URL, "socket_timeout": 20, "socket_connect_timeout": 3}],
            # Capacity is per process for all its sockets together, so far above the default.
            "capacity": 10_000,
            "expiry": 10,
        },
    }
}
# How chat messages reach the sockets: "pubsub" or "group" (see chat/fanout.py).
CHAT_FANOUT = env("CHAT_FANOUT", "") or "pubsub"
# Messages kept in Redis per channel once they are stored in Postgres.
CHAT_STREAM_MAXLEN = int(env("CHAT_STREAM_MAXLEN", "1000"))
CHAT_CLAIM_IDLE_MS = 30_000
CHAT_SEND_QUEUE = int(env("CHAT_SEND_QUEUE", "256"))
CHAT_SEND_TIMEOUT_SECONDS = 10
CHAT_RATE_LIMIT = int(env("CHAT_RATE_LIMIT", "20"))
CHAT_RATE_WINDOW_SECONDS = int(env("CHAT_RATE_WINDOW_SECONDS", "30"))
CHAT_REPLAY_LIMIT = int(env("CHAT_REPLAY_LIMIT", "500"))
CHAT_MAX_CONNECTIONS_PER_IP = int(env("CHAT_MAX_CONNECTIONS_PER_IP", "50"))
CHAT_FRAME_BURST = 60
CHAT_FRAMES_PER_SECOND = 10
CHAT_USER_RECHECK_SECONDS = 30
# Anonymous viewers one address may account for in one channel.
ANON_VIEWERS_PER_IP = int(env("ANON_VIEWERS_PER_IP", "20"))

# Password of the demo accounts made by `make demo`; empty disables them.
DEMO_PASSWORD = env("DEMO_PASSWORD", "")

# Followers notified by one task when a channel goes live.
NOTIFY_CHUNK_SIZE = int(env("NOTIFY_CHUNK_SIZE", "5000"))

# Media server integration. The secrets travel inside URLs, so they must be URL-safe.
INTERNAL_SECRET = env("INTERNAL_SECRET")
RELAY_USER = "relay"
RELAY_PASSWORD = env("RELAY_PASSWORD")
CONTROL_API_USER = "control"
CONTROL_API_PASSWORD = env("CONTROL_API_PASSWORD")
MEDIAMTX_API_URL = env("MEDIAMTX_API_URL", "http://mediamtx:9997")
STREAM_RECONNECT_GRACE_SECONDS = int(env("STREAM_RECONNECT_GRACE_SECONDS", "30"))

CELERY_BROKER_URL = REDIS_URL
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_ACKS_LATE = True
CELERY_TIMEZONE = "UTC"
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# Tasks of a worker that died are redelivered after this long (Redis broker).
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 300}
CELERY_BEAT_SCHEDULE = {
    "beat-heartbeat": {"task": "streamline.core.tasks.beat_heartbeat", "schedule": 10.0},
    "recompute-presence": {
        "task": "streamline.presence.tasks.recompute_presence",
        "schedule": 5.0,
        "options": {"expires": 4},
    },
    "persist-chat": {
        "task": "streamline.chat.tasks.persist_chat",
        "schedule": 1.0,
        "options": {"expires": 1},
    },
    "reconcile-streams": {
        "task": "streamline.media.tasks.reconcile_streams",
        "schedule": 15.0,
        "options": {"expires": 14},
    },
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "streamline.core.logging.JsonFormatter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {
        name: {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO"), "propagate": False}
        for name in ("django", "uvicorn", "celery", "streamline")
    }
    # Off for good: it logs query strings. RequestIdMiddleware logs paths only. Listed here
    # because configuring "uvicorn" would otherwise undo uvicorn's --no-access-log.
    | {"uvicorn.access": {"handlers": [], "propagate": False}}
    # One line per task run is noise with tasks every second; failures still log.
    | {
        name: {"level": "WARNING"}
        for name in ("celery.app.trace", "celery.worker.strategy", "celery.beat")
    },
}
