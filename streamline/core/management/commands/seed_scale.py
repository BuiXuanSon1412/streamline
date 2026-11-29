"""Load a large synthetic data set with COPY, for the load tests (`make seed`).

Only into an empty database, and only where SEED_ALLOWED=1 (compose.bench.yaml).

Users `load<id>`, channels `load-<id>`; user n owns channel n. Channel 1 is the big
one: --big-followers followers and --hot-messages chat messages. Followers of the
other channels fall off roughly as 1/rank^0.8. The first --live channels are live.
Seeded accounts cannot log in with a password.
"""

import io
import os
import random
import secrets
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from streamline.accounts.models import User

CATEGORIES = ["games", "music", "talk", "art", "science", "sport", "cooking", "coding"]
WORDS = ["so", "this", "is", "the", "best", "stream", "what", "a", "play", "hello", "gg", "wow"]
BLOCK = 20_000
HOT_CHANNELS = 1000  # Channels that have chat history.
# Loaded without their indexes and constraints, which are rebuilt afterwards: far faster,
# and no per-row foreign key check queued in the server's memory.
BIG_TABLES = ["channels_follow", "chat_chatmessage"]


def _timestamp(moment: datetime) -> str:
    return moment.isoformat()


class Command(BaseCommand):
    help = "Bulk-load synthetic users, channels, follows and chat messages."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--users", type=int, default=1_000_000)
        parser.add_argument("--channels", type=int, default=100_000)
        parser.add_argument("--follows", type=int, default=10_000_000)
        parser.add_argument("--messages", type=int, default=10_000_000)
        parser.add_argument("--big-followers", type=int, default=100_000)
        parser.add_argument("--hot-messages", type=int, default=2_000_000)
        parser.add_argument("--live", type=int, default=1000)
        parser.add_argument("--seed", type=int, default=1, help="random seed")

    def handle(self, *args, **options) -> None:
        if os.environ.get("SEED_ALLOWED") != "1":
            raise CommandError("Seeding is for the load test stack only: use `make seed`.")
        if User.objects.exists():
            raise CommandError("The database is not empty. `make bench-down` removes it.")
        users, channels = options["users"], options["channels"]
        if not (0 < options["live"] <= channels <= users):
            raise CommandError("Need 0 < --live <= --channels <= --users.")
        if options["big_followers"] > users - 1:
            raise CommandError("--big-followers must be smaller than --users.")

        self.random = random.Random(options["seed"])  # noqa: S311 - synthetic data
        self.now = datetime.now(UTC)
        self.began = time.monotonic()
        with transaction.atomic():
            counts = self._follower_counts(channels, users, options)
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
                cursor.execute("SET LOCAL maintenance_work_mem = '256MB'")
            self._users(users)
            self._channels(counts)
            rebuild = self._drop_indexes()
            self._follows(counts, users)
            self._messages(options, channels, users)
            self._rebuild(rebuild)
            self._sessions(options["live"])
            self._reset_sequences()
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE")
        self._say("done")

    def _say(self, text: str) -> None:
        self.stdout.write(f"[{time.monotonic() - self.began:6.0f}s] {text}")

    def _copy(self, table: str, columns: str, rows: Iterable[str]) -> int:
        """COPY tab-separated lines. The values must need no escaping."""
        total = 0
        buffer = io.StringIO()
        with (
            connection.cursor() as cursor,
            cursor.copy(f"COPY {table} ({columns}) FROM STDIN") as copy,
        ):
            for row in rows:
                buffer.write(row)
                buffer.write("\n")
                total += 1
                if not total % BLOCK:
                    copy.write(buffer.getvalue())
                    buffer = io.StringIO()
            copy.write(buffer.getvalue())
        self._say(f"{table}: {total:,} rows")
        return total

    def _drop_indexes(self) -> list[str]:
        """Drop all but the primary keys of the big tables; return how to restore them."""
        quote = connection.ops.quote_name
        drops, rebuild = [], []
        with connection.cursor() as cursor:
            for table in BIG_TABLES:
                cursor.execute(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = %s AND"
                    " indexname NOT IN (SELECT conname FROM pg_constraint)",
                    [table],
                )
                for name, definition in cursor.fetchall():
                    drops.append(f"DROP INDEX {quote(name)}")
                    rebuild.append(definition)
                cursor.execute(
                    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE"
                    " conrelid = %s::regclass AND contype IN ('f', 'u') ORDER BY contype DESC",
                    [table],
                )
                for name, definition in cursor.fetchall():  # unique first, then foreign keys
                    drops.append(f"ALTER TABLE {quote(table)} DROP CONSTRAINT {quote(name)}")
                    rebuild.append(
                        f"ALTER TABLE {quote(table)} ADD CONSTRAINT {quote(name)} {definition}"
                    )
            for statement in drops:
                cursor.execute(statement)
        return rebuild

    def _rebuild(self, statements: list[str]) -> None:
        with connection.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
        self._say(f"rebuilt {len(statements)} indexes and constraints")

    def _follower_counts(self, channels: int, users: int, options: dict) -> list[int]:
        """How many followers each channel gets; index 0 is channel 1."""
        big = options["big_followers"]
        remaining = max(options["follows"] - big, 0)
        weights = [rank**-0.8 for rank in range(1, channels)]
        scale = remaining / sum(weights) if weights else 0
        most = min(users - 1, big // 2 or users - 1)
        counts = [min(int(weight * scale), most) for weight in weights]
        # Rounding down and the cap leave a rest: spread it evenly.
        rest = remaining - sum(counts)
        if counts and rest > 0:
            each, extra = divmod(rest, len(counts))
            counts = [min(c + each + (i < extra), users - 1) for i, c in enumerate(counts)]
        return [big, *counts]

    def _users(self, users: int) -> None:
        joined = _timestamp(self.now - timedelta(days=400))
        self._copy(
            "accounts_user",
            "id, password, is_superuser, username, first_name, last_name, email,"
            " is_staff, is_active, date_joined",
            (f"{n}\t!{n:040d}\tf\tload{n}\t\t\t\tf\tt\t{joined}" for n in range(1, users + 1)),
        )

    def _channels(self, counts: list[int]) -> None:
        created = _timestamp(self.now - timedelta(days=300))
        self._copy(
            "channels_channel",
            "id, owner_id, slug, title, category, stream_key_hash, follower_count,"
            " slow_mode_seconds, followers_only, created_at",
            (
                # A random hash matches no key anyone could guess.
                f"{n}\t{n}\tload-{n}\tLoad test channel {n}\t{CATEGORIES[n % len(CATEGORIES)]}"
                f"\t{secrets.token_hex(32)}\t{count}\t0\tf\t{created}"
                for n, count in enumerate(counts, start=1)
            ),
        )

    def _follows(self, counts: list[int], users: int) -> None:
        followed = _timestamp(self.now - timedelta(days=100))

        def rows():
            for channel, count in enumerate(counts, start=1):
                # Distinct users other than the owner (user id == channel id).
                for pick in self.random.sample(range(1, users), count):
                    user = pick + 1 if pick >= channel else pick
                    yield f"{user}\t{channel}\t{followed}"

        self._copy("channels_follow", "user_id, channel_id, created_at", rows())

    def _messages(self, options: dict, channels: int, users: int) -> None:
        total = options["messages"]
        hot = min(options["hot_messages"], total)
        others = min(HOT_CHANNELS, channels) - 1
        start = self.now - timedelta(days=60)
        step = timedelta(days=59) / max(total, 1)
        randrange = self.random.randrange
        texts = [
            " ".join(self.random.choices(WORDS, k=self.random.randint(2, 12))) for _ in range(1000)
        ]

        def rows():
            for n in range(total):
                moment = start + step * n
                milliseconds = int(moment.timestamp() * 1000)
                # The big channel's messages are spread evenly among all the others.
                if others <= 0 or (n * hot) // total != ((n + 1) * hot) // total:
                    channel = 1
                else:
                    channel = 2 + randrange(others)
                yield (
                    f"{channel}\t{milliseconds:015d}-{n % 10_000_000_000:010d}"
                    f"\t{1 + randrange(users)}\t{texts[randrange(1000)]}"
                    f"\t{_timestamp(moment)}\tf"
                )

        self._copy(
            "chat_chatmessage", "channel_id, stream_id, user_id, text, created_at, deleted", rows()
        )

    def _sessions(self, live: int) -> None:
        started = _timestamp(self.now - timedelta(hours=1))
        self._copy(
            "channels_streamsession",
            "channel_id, status, started_at, peak_viewers, source_id",
            (f"{n}\tLIVE\t{started}\t0\tseed-{n}" for n in range(1, live + 1)),
        )

    def _reset_sequences(self) -> None:
        with connection.cursor() as cursor:
            for table in ("accounts_user", "channels_channel"):
                cursor.execute(
                    "SELECT setval(pg_get_serial_sequence(%s, 'id'),"  # noqa: S608 - constants
                    f" (SELECT max(id) FROM {table}))",
                    [table],
                )
