from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import CONTROL_API_PASSWORD, INTERNAL_SECRET, RELAY_PASSWORD, SECRET_KEY

DEBUG = False
DEMO_PASSWORD = ""  # No accounts with a known password.
if SECRET_KEY.startswith("dev-only") or len(SECRET_KEY) < 50:
    raise ImproperlyConfigured("DJANGO_SECRET_KEY must be a long random value in production")
for _name, _value in (
    ("INTERNAL_SECRET", INTERNAL_SECRET),
    ("RELAY_PASSWORD", RELAY_PASSWORD),
    ("CONTROL_API_PASSWORD", CONTROL_API_PASSWORD),
):
    if _value.startswith("dev-only") or len(_value) < 32:
        raise ImproperlyConfigured(f"{_name} must be a long random value in production")
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
