"""Recent messages come from the Redis stream, older ones from Postgres."""

from . import store
from .models import ChatMessage


def _from_row(row: ChatMessage) -> store.Message:
    return store.Message(store.unpadded(row.stream_id), row.user.username, row.text, row.user_id)


def stored_before(channel_id: int, limit: int, before: str | None = None, after: str | None = None):
    """Rows of the newest `limit` stored messages with after < id < before, newest first."""
    rows = ChatMessage.objects.filter(channel_id=channel_id, deleted=False)
    if before:
        rows = rows.filter(stream_id__lt=store.sortable(before))
    if after:
        rows = rows.filter(stream_id__gt=store.sortable(after))
    return rows.select_related("user").order_by("-stream_id")[:limit]


def recent(
    channel_id: int, limit: int, before: str | None = None, after: str | None = None
) -> list[store.Message]:
    """The newest `limit` messages with after < id < before, oldest first."""
    messages = store.read_before(channel_id, before, limit, after)
    if len(messages) >= limit:
        return messages
    # Everything trimmed from the stream is in Postgres.
    boundary = messages[0].id if messages else before
    older = stored_before(channel_id, limit - len(messages), boundary, after)
    return [_from_row(row) for row in reversed(older)] + messages


def missed(channel_id: int, after: str, limit: int) -> tuple[list[store.Message], bool]:
    """What a reconnecting client has not seen. If there is more than `limit`, only the
    newest `limit` and True for the gap."""
    messages = recent(channel_id, limit + 1, after=after)
    if len(messages) > limit:
        return messages[1:], True
    return messages, False
