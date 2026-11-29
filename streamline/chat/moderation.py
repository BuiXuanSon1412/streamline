"""Moderation: stored in Postgres (with an audit record), applied in Redis, announced
to every process over pub/sub."""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from streamline.accounts.models import User
from streamline.channels.models import Channel

from . import bus, state, store
from .models import Ban, BannedTerm, ChannelRole, ChatMessage, ModerationAction

OWNER, ADMIN, MODERATOR = "owner", "admin", "moderator"
Action = ModerationAction.Action


class NotAllowed(Exception):
    pass


def role_of(user, channel: Channel) -> str | None:
    if user.pk == channel.owner_id:
        return OWNER
    if user.is_staff:
        return ADMIN
    if ChannelRole.objects.filter(channel=channel, user=user).exists():
        return MODERATOR
    return None


def require_role(actor, channel: Channel, *roles: str) -> str:
    role = role_of(actor, channel)
    if role not in (roles or (OWNER, ADMIN, MODERATOR)):
        raise NotAllowed("You cannot moderate this channel.")
    return role


def _require_authority_over(actor, channel: Channel, target) -> None:
    """Nobody acts on themselves or the owner; moderators not on each other or admins."""
    role = require_role(actor, channel)
    if target.pk == actor.pk:
        raise NotAllowed("You cannot moderate yourself.")
    target_role = role_of(target, channel)
    if target_role == OWNER or (role == MODERATOR and target_role is not None):
        raise NotAllowed("You cannot moderate this user.")


def _audit(channel: Channel, actor, action: str, target=None, **fields) -> None:
    ModerationAction.objects.create(
        channel=channel, actor=actor, action=action, target=target, **fields
    )


def _row(channel: Channel, message: store.Message) -> ChatMessage:
    return ChatMessage(
        channel_id=channel.pk,
        stream_id=store.sortable(message.id),
        user_id=message.user_id,
        text=message.text,
        created_at=message.sent_at,
        deleted=True,
    )


def _store_as_deleted(channel: Channel, messages: list[store.Message]) -> None:
    """Upsert, so it holds whether or not the writer has stored the message yet."""
    ChatMessage.objects.bulk_create(
        [_row(channel, message) for message in messages],
        update_conflicts=True,
        update_fields=["deleted"],
        unique_fields=["channel", "stream_id"],
    )


def _restrict(actor, channel: Channel, target, until, reason: str, action: str) -> None:
    _require_authority_over(actor, channel, target)
    with transaction.atomic():
        Ban.objects.update_or_create(
            channel=channel,
            user=target,
            defaults={"until": until, "by": actor, "reason": reason},
        )
        # A restricted moderator must not keep the power to lift the restriction.
        ChannelRole.objects.filter(channel=channel, user=target).delete()
        _audit(channel, actor, action, target, reason=reason, until=until)
    # From here no new message of theirs is accepted, so the sweep below is complete.
    seconds = None if until is None else max(int((until - timezone.now()).total_seconds()), 1)
    state.set_restriction(channel.pk, target.pk, banned=True, seconds=seconds)
    theirs = [m for m in store.all_messages(channel.pk) if m.user_id == target.pk]
    _store_as_deleted(channel, theirs)
    store.remove(channel.pk, [m.id for m in theirs])
    bus.publish(
        channel.pk,
        {"type": "clear_user", "user": target.username},
        target.pk,
        "banned" if until is None else "timed_out",
    )


def timeout(actor, channel: Channel, target, seconds: int, reason: str = "") -> None:
    until = timezone.now() + timedelta(seconds=seconds)
    _restrict(actor, channel, target, until, reason, Action.TIMEOUT)


def ban(actor, channel: Channel, target, reason: str = "") -> None:
    _restrict(actor, channel, target, None, reason, Action.BAN)


def unban(actor, channel: Channel, target) -> None:
    _require_authority_over(actor, channel, target)
    with transaction.atomic():
        Ban.objects.filter(channel=channel, user=target).delete()
        _audit(channel, actor, Action.UNBAN, target)
    state.set_restriction(channel.pk, target.pk, banned=False)
    bus.publish(channel.pk, None, target.pk, "unbanned")


def delete_message(actor, channel: Channel, message_id: str) -> bool:
    """False if there is no such message."""
    require_role(actor, channel)
    message = store.get(channel.pk, message_id)
    if message is None:
        row = ChatMessage.objects.filter(
            channel=channel, stream_id=store.sortable(message_id), deleted=False
        ).first()
        if row is None:
            return False
        author_id = row.user_id
    else:
        author_id = message.user_id
    author = User.objects.filter(pk=author_id).first()
    if author is None:  # The account is gone, and the message with it.
        return False
    if author.pk != actor.pk:
        _require_authority_over(actor, channel, author)
    with transaction.atomic():
        if message:
            _store_as_deleted(channel, [message])
        else:
            ChatMessage.objects.filter(
                channel=channel, stream_id=store.sortable(message_id)
            ).update(deleted=True)
        _audit(channel, actor, Action.DELETE, author, detail=message_id)
    store.remove(channel.pk, [message_id])
    bus.publish(channel.pk, {"type": "delete", "id": message_id})
    return True


def add_moderator(actor, channel: Channel, target) -> None:
    require_role(actor, channel, OWNER, ADMIN)
    if target.pk == channel.owner_id:
        raise NotAllowed("The owner needs no moderator role.")
    with transaction.atomic():
        ChannelRole.objects.get_or_create(
            channel=channel, user=target, defaults={"role": ChannelRole.Role.MODERATOR}
        )
        _audit(channel, actor, Action.ADD_MODERATOR, target)


def remove_moderator(actor, channel: Channel, target) -> None:
    require_role(actor, channel, OWNER, ADMIN)
    with transaction.atomic():
        ChannelRole.objects.filter(channel=channel, user=target).delete()
        _audit(channel, actor, Action.REMOVE_MODERATOR, target)


def add_term(actor, channel: Channel, term: str) -> BannedTerm:
    require_role(actor, channel)
    with transaction.atomic():
        row, _ = BannedTerm.objects.get_or_create(channel=channel, term=term.casefold())
        _audit(channel, actor, Action.ADD_TERM, detail=term)
    return row


def remove_term(actor, channel: Channel, term_id: int) -> bool:
    require_role(actor, channel)
    row = BannedTerm.objects.filter(channel=channel, pk=term_id).first()
    if row is None:
        return False
    with transaction.atomic():
        _audit(channel, actor, Action.REMOVE_TERM, detail=row.term)
        row.delete()
    return True
