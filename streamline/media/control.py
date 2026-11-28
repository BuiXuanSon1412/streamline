"""Client for the MediaMTX Control API (v3). Paths contain stream keys: never log them."""

import base64
import json
import logging
import urllib.parse
import urllib.request

from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 5


def _request(path: str, method: str = "GET") -> bytes:
    credential = f"{settings.CONTROL_API_USER}:{settings.CONTROL_API_PASSWORD}"
    request = urllib.request.Request(  # noqa: S310 - fixed internal http URL
        f"{settings.MEDIAMTX_API_URL}{path}",
        method=method,
        headers={"Authorization": f"Basic {base64.b64encode(credential.encode()).decode()}"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        return response.read()


def list_paths() -> list[dict]:
    """Every path the media server currently knows. Raises if it cannot be asked."""
    items: list[dict] = []
    page = 0
    while True:
        data = json.loads(_request(f"/v3/paths/list?itemsPerPage=500&page={page}"))
        items.extend(data["items"])
        page += 1
        if page >= data["pageCount"]:
            return items


def kick_publisher(source_id: str) -> bool:
    """Disconnect an RTMP publisher. Best effort: returns False if it could not."""
    if not source_id:
        return False
    try:
        _request(f"/v3/rtmp/conns/kick/{urllib.parse.quote(source_id, safe='')}", method="POST")
    except OSError:
        logger.warning("could not disconnect publisher %s", source_id)
        return False
    return True
