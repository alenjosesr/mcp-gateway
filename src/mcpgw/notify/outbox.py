"""Queue a notification in the same transaction as the event that caused it.

Why this exists: if the event commits, its messages commit with it, so a
restart of ``control`` loses none; if it rolls back, nothing is sent about
something that didn't happen. Queuing is a savepoint that never fails the
caller's transaction: a broken notification must not undo a health result or a
token renewal.

Repeats are limited here, per channel and subject (a server, a sign-in, a key):

* the same alert again within ``MCPGW_NOTIFY_REPEAT`` is dropped;
* a recovery is sent only if the channel's last message on that subject was
  an alert, so nobody hears "works again" about something they never heard
  was broken, and never twice.

A flapping server still shows every change: suppressing only exact repeats
keeps the channel's picture of the world correct.

Two copies may queue about the same subject at the same moment (both see a
server go down). Each takes a transaction lock on (channel, subject) before
it looks at the last message, so the second waits for the first to commit
and then sees its message. Times are the database's, like the sender's.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import any_, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpgw.db.models import NotifyChannel, NotifyOutbox
from mcpgw.notify.messages import Message

log = logging.getLogger("mcpgw.notify")


def suppressed(
    message: Message,
    last: tuple[str, str, datetime] | None,
    now: datetime,
    repeat: timedelta,
) -> bool:
    """Whether to skip ``message``, given the channel's last ``(event, title, created_at)``.

    The rules are in the module docstring. Review requests repeat only when
    their tool list is the same, so a tool whose description holds today's
    date doesn't ping every few minutes.
    """
    if message.event == "resolved":
        return last is None or last[0] != "alert"
    if last is None:
        return False
    event, title, at = last
    return event == message.event and title == message.title and now - at < repeat


async def enqueue(
    session: AsyncSession,
    message: Message,
    *,
    subject: str,
    repeat: timedelta,
) -> int:
    """Queue ``message`` for every switched-on channel that wants it. Returns how many.

    Runs inside the caller's transaction, in a savepoint: any error is logged
    and swallowed, so the caller's own change still commits.
    """
    queued = 0
    subject = subject[:300]
    try:
        async with session.begin_nested():
            channel_ids = (
                await session.scalars(
                    select(NotifyChannel.id)
                    .where(
                        NotifyChannel.enabled, literal(message.topic) == any_(NotifyChannel.events)
                    )
                    # One order everywhere, so two copies take the locks below in turn.
                    .order_by(NotifyChannel.id)
                )
            ).all()
            now = await session.scalar(select(func.now()))
            for channel_id in channel_ids:
                # Held until the caller's transaction ends: a second copy queuing
                # the same thing waits here, then sees this message as the last.
                key = func.hashtextextended(f"notify:{channel_id}:{subject}", 0)
                await session.execute(select(func.pg_advisory_xact_lock(key)))
                last = (
                    await session.execute(
                        select(
                            NotifyOutbox.event,
                            NotifyOutbox.message["title"].astext,
                            NotifyOutbox.created_at,
                        )
                        .where(
                            NotifyOutbox.channel_id == channel_id,
                            NotifyOutbox.subject == subject,
                        )
                        .order_by(NotifyOutbox.created_at.desc(), NotifyOutbox.id.desc())
                        .limit(1)
                    )
                ).first()
                if suppressed(message, tuple(last) if last else None, now, repeat):
                    continue
                session.add(
                    NotifyOutbox(
                        channel_id=channel_id,
                        event=message.event,
                        subject=subject,
                        message=message.to_json(),
                        state="pending",
                        attempts=0,
                        next_attempt_at=now,
                        created_at=now,
                    )
                )
                queued += 1
            await session.flush()
    except Exception as error:
        log.warning("Couldn't queue a notification: %s", error, extra={"subject": subject})
        return 0
    return queued
