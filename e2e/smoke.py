"""End-to-end checks, run inside the compose network and through the reverse proxy.

Standard library plus `websockets`. e2e/run.sh starts and stops the broadcaster between steps.
Progress goes to stderr; stdout carries only the value the shell script needs.
"""

import contextlib
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect as ws_connect

BASE = "http://caddy:8080"
HOST = "localhost:8080"  # what a browser on the host would send
GRACE = 30

opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def log(message: str) -> None:
    print(f"  e2e: {message}", file=sys.stderr, flush=True)


def fail(message: str) -> None:
    sys.exit(f"  e2e FAILED: {message}")


def request(path: str, body: dict | None = None, token: str = "", method: str = ""):
    """Return (status, body bytes, final URL)."""
    headers = {"Host": HOST, "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(  # noqa: S310
        urllib.parse.urljoin(BASE, path), data=data, headers=headers, method=method or None
    )
    try:
        with opener.open(req, timeout=10) as response:
            return response.status, response.read(), response.url
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.url


def get_json(path: str) -> dict:
    status, body, _ = request(path)
    if status != 200:
        fail(f"GET {path} returned {status}")
    return json.loads(body)


def expect(status: int, wanted: int, what: str) -> None:
    if status != wanted:
        fail(f"{what}: expected HTTP {wanted}, got {status}")


def playable(playback_url: str) -> bool:
    """Follow the master playlist down to one media segment, like a player would."""
    url = playback_url
    for _ in range(3):
        status, body, final_url = request(url)
        if status != 200:
            return False
        if not body.startswith(b"#EXTM3U"):
            return len(body) > 0 and url != playback_url
        entries = [line for line in body.decode().splitlines() if line and line[0] != "#"]
        if not entries:
            return False
        url = urllib.parse.urljoin(final_url, entries[-1])
    return False


def wait_until_playable(slug: str, timeout: float) -> dict:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        channel = get_json(f"/api/v1/channels/{slug}")
        if channel["is_live"] and playable(channel["playback_url"]):
            log(f"live and playable through the proxy after {time.monotonic() - started:.1f}s")
            return channel
        time.sleep(1)
    fail(f"channel {slug} was not live and playable within {timeout:.0f}s")


def sign_up(username: str, password: str) -> str:
    credentials = {"username": username, "password": password}
    expect(request("/api/v1/auth/register", credentials)[0], 201, "register")
    return log_in(username, password)


def log_in(username: str, password: str) -> str:
    status, body, _ = request("/api/v1/auth/token", {"username": username, "password": password})
    expect(status, 200, "token")
    return json.loads(body)["access"]


def notifications_for(slug: str, password: str) -> list[dict]:
    token = log_in(f"{slug}-fan", password)
    status, body, _ = request("/api/v1/notifications", token=token)
    expect(status, 200, "list notifications")
    return [item for item in json.loads(body)["results"] if item["channel"] == slug]


def check_notified_once(slug: str, password: str) -> None:
    deadline = time.monotonic() + 15
    while not (found := notifications_for(slug, password)):
        if time.monotonic() > deadline:
            fail("the follower was not notified")
        time.sleep(1)
    if len(found) != 1:
        fail(f"expected one notification, found {len(found)}")


def check_viewers(slug: str, password: str) -> None:
    """Two anonymous browsers (one with two tabs) and the follower: three viewers."""
    token = log_in(f"{slug}-fan", password)
    path = f"/api/v1/channels/{slug}/heartbeat"
    for session_id in ("e2e-browser-aaaaaaaa", "e2e-browser-aaaaaaaa", "e2e-browser-bbbbbbbb"):
        expect(request(path, {"session_id": session_id})[0], 200, "heartbeat")
    expect(request(path, {}, token)[0], 200, "signed-in heartbeat")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        listed = {c["slug"]: c["viewers"] for c in get_json("/api/v1/streams?category=e2e")}
        if listed.get(slug) == 3 and get_json(f"/api/v1/channels/{slug}")["viewers"] == 3:
            log("3 viewers counted; the live list shows them")
            return
        time.sleep(1)
    fail(f"expected 3 viewers in the live list, got {listed.get(slug)}")


def check_chat(slug: str, password: str) -> None:
    """Through the proxy: several sockets (spread over the API processes) see the same."""
    token = log_in(f"{slug}-fan", password)
    url = f"ws://caddy:8080/ws/chat/{slug}/"

    def receive(socket) -> dict:
        return json.loads(socket.recv(timeout=10))

    with contextlib.ExitStack() as stack:  # closes every socket on the way out
        sockets = [stack.enter_context(ws_connect(url, open_timeout=10)) for _ in range(6)]
        for socket in sockets:
            socket.send(json.dumps({"type": "ping"}))
            if receive(socket).get("code") != "pong":
                fail("chat did not answer a ping")
        sockets[1].send(json.dumps({"type": "msg", "text": "anonymous"}))
        if receive(sockets[1]).get("code") != "auth_required":
            fail("an anonymous connection could send")
        time.sleep(12)  # quiet sockets must survive longer than any internal timeout
        sender = sockets[0]
        sender.send(json.dumps({"type": "auth", "token": token}))
        if receive(sender).get("code") != "authenticated":
            fail("chat authentication failed")
        texts = [f"message {number}" for number in range(5)]
        for text in texts:
            sender.send(json.dumps({"type": "msg", "text": text}))
        seen = [[receive(socket) for _ in texts] for socket in sockets]
    if any(frames != seen[0] for frames in seen):
        fail("sockets saw different messages or a different order")
    if [frame.get("text") for frame in seen[0]] != texts:
        fail("chat messages are missing or out of order")
    history = get_json(f"/api/v1/channels/{slug}/chat?limit=5")
    if [item["id"] for item in history] != [frame["id"] for frame in seen[0]]:
        fail("chat history does not match what was delivered")
    log("chat: 6 idle sockets received the same 5 messages in order; history matches")


def check_moderation(slug: str, password: str, owner_token: str) -> None:
    """A ban reaches every socket (so every API process) and blocks at once."""
    url = f"ws://caddy:8080/ws/chat/{slug}/"
    token = log_in(f"{slug}-fan", password)

    def receive(socket) -> dict:
        return json.loads(socket.recv(timeout=10))

    with contextlib.ExitStack() as stack:
        sockets = [stack.enter_context(ws_connect(url, open_timeout=10)) for _ in range(6)]
        for socket in sockets:
            socket.send(json.dumps({"type": "ping"}))
            receive(socket)
        sockets[0].send(json.dumps({"type": "auth", "token": token}))
        receive(sockets[0])
        body = {"username": f"{slug}-fan"}
        status = request(f"/api/v1/channels/{slug}/mod/ban", body, owner_token)[0]
        expect(status, 204, "ban")
        for socket in sockets:
            if receive(socket) != {"type": "clear_user", "user": f"{slug}-fan"}:
                fail("a socket did not receive the ban")
        if receive(sockets[0]).get("code") != "banned":
            fail("the banned user was not told")
        sockets[0].send(json.dumps({"type": "msg", "text": "after the ban"}))
        if receive(sockets[0]).get("code") != "banned":
            fail("a banned user could still send")
    if get_json(f"/api/v1/channels/{slug}/chat?limit=100"):
        fail("a banned user's messages are still in the history")
    log("moderation: the ban reached all 6 sockets and cleared the history")


def check_edges(slug: str, key: str) -> None:
    """What the proxy and the server must refuse, and what must never show the key."""
    for path in (
        "/api/../internal/media/auth",
        "/api/%2e%2e/internal/media/auth",
        "//internal/media/auth",
        "/hls/live/%2e%2e/ingest/x/index.m3u8",
    ):
        status = request(BASE + path, {}, method="POST")[0]  # a bare // would name a host
        if status not in (404, 405):
            fail(f"{path} answered {status}")
    expect(request("/api/v1/auth/token", {"x": "a" * 100_000})[0], 413, "oversized body")
    with opener.open(urllib.request.Request(f"{BASE}/", headers={"Host": HOST})) as page:  # noqa: S310
        if "default-src 'self'" not in page.headers.get("Content-Security-Policy", ""):
            fail("the web page has no content security policy")
    with ws_connect("ws://caddy:8080/ws/nothing-here", open_timeout=10) as socket:
        try:
            socket.recv(timeout=10)
            fail("an unknown WebSocket path was served")
        except ConnectionClosed:
            pass
    for path in (
        f"/api/v1/channels/{slug}",
        "/api/v1/streams?limit=100",
        f"/api/v1/channels/{slug}/chat",
        "/api/schema/",
    ):
        status, body, _ = request(path)
        if status != 200 or key.encode() in body:
            fail(f"{path}: status {status}, or it shows the stream key")
    log("proxy refuses internal and oversized requests; public responses hide the key")


def rotate(slug: str, password: str) -> None:
    token = log_in(slug, password)
    url = f"/api/v1/channels/{slug}/stream-key/rotate"
    expect(request(url, token=token, method="POST")[0], 200, "rotate")


def stays_offline(slug: str) -> None:
    for _ in range(8):
        if get_json(f"/api/v1/channels/{slug}")["is_live"]:
            fail("a revoked stream key could still go live")
        time.sleep(1)
    log("the old stream key no longer works")


def setup(slug: str) -> None:
    expect(request("/internal/media/auth", {}, method="POST")[0], 404, "/internal via proxy")
    expect(request("/hls/ingest/anything/index.m3u8")[0], 404, "/hls/ingest via proxy")

    password = secrets.token_urlsafe(24)  # one for both test accounts
    token = sign_up(slug, password)
    status, body, _ = request(
        "/api/v1/channels", {"slug": slug, "title": "e2e", "category": "e2e"}, token
    )
    expect(status, 201, "create channel")
    if get_json(f"/api/v1/channels/{slug}")["is_live"]:
        fail("a new channel must not be live")
    fan = sign_up(f"{slug}-fan", password)
    expect(request(f"/api/v1/channels/{slug}/follow", token=fan, method="POST")[0], 200, "follow")
    log(f"created channel {slug} with one follower")
    print(json.loads(body)["stream_key"], password)


def live(slug: str, password: str) -> None:
    channel = wait_until_playable(slug, 30)
    check_edges(slug, os.environ["E2E_STREAM_KEY"])
    if slug not in [item["slug"] for item in get_json("/api/v1/streams?category=e2e")]:
        fail("live channel is missing from /api/v1/streams")
    check_viewers(slug, password)
    check_notified_once(slug, password)
    log("the follower was notified once")
    check_chat(slug, password)
    check_moderation(slug, password, log_in(slug, password))
    print(channel["started_at"])


def resumed(slug: str, started_at: str, password: str) -> None:
    wait_until_playable(slug, 30)
    # Outlive the grace period of the earlier disconnect: its end task must not fire.
    deadline = time.monotonic() + GRACE + 5
    while time.monotonic() < deadline:
        channel = get_json(f"/api/v1/channels/{slug}")
        if not channel["is_live"] or channel["started_at"] != started_at:
            fail("the reconnect did not resume the same session")
        time.sleep(3)
    check_notified_once(slug, password)
    log("brief reconnect kept the same session and sent no second notification")


def ended(slug: str) -> None:
    stopped = time.monotonic()
    while time.monotonic() - stopped < GRACE + 30:
        channel = get_json(f"/api/v1/channels/{slug}")
        elapsed = time.monotonic() - stopped
        if not channel["is_live"]:
            # A few seconds of slack: the clock here starts after the broadcaster stopped.
            if elapsed < GRACE - 5:
                fail(f"session ended after only {elapsed:.0f}s, before the grace period")
            if channel["playback_url"] is not None:
                fail("an offline channel still exposes a playback URL")
            log(f"session ended {elapsed:.0f}s after the broadcaster stopped")
            return
        time.sleep(2)
    fail("session did not end after the broadcaster stopped")


if __name__ == "__main__":
    step, *args = sys.argv[1:]
    steps = (setup, live, resumed, ended, rotate, stays_offline)
    {function.__name__: function for function in steps}[step](*args)
