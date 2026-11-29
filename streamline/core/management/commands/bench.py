"""Helpers for the load tests (loadtest/run.sh): inputs for k6, the checks run after a
load, and the measurements k6 cannot make itself."""

import json
import statistics
import sys
import time
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import Count, Max, Min
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from streamline.accounts.models import User
from streamline.channels.models import Channel, Follow, StreamSession
from streamline.chat import history, store, writer
from streamline.chat.models import ChatMessage
from streamline.core.redis import get_redis
from streamline.notifications.models import Notification
from streamline.notifications.tasks import fan_out_live

WAIT_SECONDS = 300


def _unwritten() -> list[str]:
    """For each stream, the id of the oldest entry that is not in Postgres yet."""
    redis = get_redis()
    oldest = []
    for channel_id in redis.smembers(store.STREAMS_KEY):
        key = store.stream_key(int(channel_id))
        if not redis.exists(key):
            continue
        group = next((g for g in redis.xinfo_groups(key) if g["name"] == writer.GROUP), None)
        delivered = group["last-delivered-id"] if group else store.START
        # The writer keeps going: pending entries may be acknowledged between two reads.
        if group and (pending := redis.xpending(key, writer.GROUP)["min"]):
            oldest.append(pending)
        elif entries := redis.xrange(key, min=f"({delivered}", count=1):
            oldest.append(entries[0][0])
    return oldest


def _wait_for_writer() -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while _unwritten():
        if time.monotonic() > deadline:
            raise CommandError("the writer did not catch up")
        time.sleep(0.5)


def _percentile(values: list[float], percent: int) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(percent / 100 * (len(ordered) - 1)))]


def check_chat(run: str, lines: list[str]) -> dict:
    """Compare what a chat load run saw with what is stored.

    `lines`: "SENT <slug> <accepted-at-most>", "REJECTED <n>" and
    "SAMPLE <slug> <id> <id> ..." (a subscriber's ids in arrival order).
    """
    sent = rejected = 0
    samples: list[tuple[str, list[str]]] = []
    for line in lines:
        kind, *rest = line.split()
        if kind == "SENT":
            sent += int(rest[1])
        elif kind == "REJECTED":
            rejected += int(rest[0])
        elif kind == "SAMPLE":
            samples.append((rest[0], [store.sortable(i) for i in rest[1:]]))

    rows = ChatMessage.objects.filter(text__startswith=f"{run} ")
    totals = rows.aggregate(rows=Count("stream_id"), texts=Count("text", distinct=True))
    stored: dict[str, list[str]] = {}
    for slug, stream_id in rows.values_list("channel__slug", "stream_id").order_by("stream_id"):
        stored.setdefault(slug, []).append(stream_id)

    problems = []
    if totals["rows"] != totals["texts"]:
        problems.append(f"{totals['rows'] - totals['texts']} messages are stored twice")
    if totals["rows"] != sent - rejected:
        problems.append(f"sent {sent}, rejected {rejected}, but {totals['rows']} are stored")
    short = 0
    for number, (slug, ids) in enumerate(samples):
        everything = stored.get(slug, [])
        if not ids:
            problems.append(f"subscriber {number} of {slug} received nothing")
            continue
        expected = [i for i in everything if ids[0] <= i <= ids[-1]]
        if ids != expected:
            problems.append(
                f"subscriber {number} of {slug}: received {len(ids)}, stored in that range"
                f" {len(expected)}, or in another order"
            )
        short += ids[-1] != everything[-1]
    return {
        "sent": sent,
        "rejected": rejected,
        "stored": totals["rows"],
        "samples": len(samples),
        "samples_missing_the_end": short,
        "problems": problems,
    }


class Command(BaseCommand):
    help = "Load test helpers."

    def add_arguments(self, parser) -> None:
        commands = parser.add_subparsers(dest="action", required=True)
        tokens = commands.add_parser("tokens", help="access tokens, as JSON")
        tokens.add_argument("--count", type=int, default=10)
        commands.add_parser("history-range", help="first and last stored ms per channel, as JSON")
        check = commands.add_parser("check-chat", help="verify a run; sample lines on stdin")
        check.add_argument("run")
        golive = commands.add_parser("golive", help="time the notification fan-out")
        golive.add_argument("--channel", default="load-1")
        golive.add_argument("--repeat", type=int, default=3)
        lag = commands.add_parser("lag", help="sample the write-behind lag")
        lag.add_argument("--seconds", type=float, default=30)
        commands.add_parser("explain", help="EXPLAIN ANALYZE the history queries")

    def handle(self, *args, **options) -> None:
        getattr(self, "_" + options["action"].replace("-", "_"))(options)

    def _tokens(self, options: dict) -> None:
        # Users without a channel, so nobody is the owner of a room they chat in.
        owners = Channel.objects.values("owner_id")
        users = User.objects.exclude(pk__in=owners).order_by("pk")[: options["count"]]
        self.stdout.write(json.dumps([str(AccessToken.for_user(user)) for user in users]))

    def _history_range(self, options: dict) -> None:
        ranges = {}
        for slug in ("load-1", "load-2", "load-10", "load-100", "load-500"):
            found = ChatMessage.objects.filter(channel__slug=slug).aggregate(
                first=Min("stream_id"), last=Max("stream_id")
            )
            if found["first"]:
                ranges[slug] = [
                    store.id_order(found["first"])[0],
                    store.id_order(found["last"])[0],
                ]
        self.stdout.write(json.dumps(ranges))

    def _check_chat(self, options: dict) -> None:
        _wait_for_writer()
        result = check_chat(options["run"], [line for line in sys.stdin if line.strip()])
        self.stdout.write(json.dumps(result))
        if result["problems"]:
            raise CommandError("the run lost, duplicated or reordered messages")

    def _golive(self, options: dict) -> None:
        channel = Channel.objects.get(slug=options["channel"])
        followers = Follow.objects.filter(channel=channel).count()
        seconds = []
        for _ in range(options["repeat"]):
            Notification.objects.filter(channel=channel).delete()
            with connection.cursor() as cursor:
                cursor.execute("VACUUM ANALYZE notifications_notification")
            StreamSession.objects.filter(channel=channel).delete()
            session = StreamSession.objects.create(channel=channel, started_at=timezone.now())
            sent = Notification.objects.filter(session=session)
            began = time.monotonic()
            fan_out_live.delay(session.pk)
            while sent.count() < followers:
                if time.monotonic() - began > WAIT_SECONDS:
                    raise CommandError(f"only {sent.count()} of {followers} after {WAIT_SECONDS}s")
                time.sleep(0.1)
            seconds.append(time.monotonic() - began)
            # Running the whole fan-out again must add nothing.
            fan_out_live.delay(session.pk)
            time.sleep(seconds[-1] + 2)
            duplicates = (
                sent.values("user_id", "type").annotate(n=Count("id")).filter(n__gt=1).count()
            )
            if duplicates or sent.count() != followers:
                raise CommandError(f"{duplicates} duplicates, {sent.count()} of {followers}")
        Notification.objects.filter(channel=channel).delete()
        # Leave the channel as seeded: live since long ago.
        StreamSession.objects.filter(channel=channel).update(
            started_at=timezone.now() - timedelta(hours=1)
        )
        self.stdout.write(
            f"followers={followers} seconds={', '.join(f'{s:.2f}' for s in seconds)}"
            f" median={statistics.median(seconds):.2f}"
            f" per_second={followers / statistics.median(seconds):.0f} duplicates=0"
        )

    def _lag(self, options: dict) -> None:
        redis = get_redis()
        samples = []
        deadline = time.monotonic() + options["seconds"]
        while time.monotonic() < deadline:
            seconds, microseconds = redis.time()
            now = seconds * 1000 + microseconds // 1000
            oldest = _unwritten()
            samples.append(max((now - store.id_order(i)[0] for i in oldest), default=0))
            time.sleep(0.25)
        self.stdout.write(
            f"samples={len(samples)} lag_ms p50={_percentile(samples, 50):.0f}"
            f" p95={_percentile(samples, 95):.0f} p99={_percentile(samples, 99):.0f}"
            f" max={max(samples):.0f}"
        )

    def _explain(self, options: dict) -> None:
        for slug in ("load-1", "load-500"):
            channel = Channel.objects.get(slug=slug)
            middle = ChatMessage.objects.filter(channel=channel).aggregate(
                first=Min("stream_id"), last=Max("stream_id")
            )
            first, last = (store.id_order(middle[k])[0] for k in ("first", "last"))
            for label, before in (("newest", None), ("middle", f"{(first + last) // 2}-0")):
                self.stdout.write(f"--- {slug}, {label} 50 ---")
                query = history.stored_before(channel.pk, 50, before)
                self.stdout.write(query.explain(analyze=True, buffers=True))
