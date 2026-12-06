import asyncio
import logging
from asyncio import to_thread
from datetime import UTC, datetime

from dramatiq import ConnectionClosed
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from blog_marketplace.auth.tasks import send_welcome_email
from blog_marketplace.database import async_session
from blog_marketplace.outbox.models import OutboxEvent

logger = logging.getLogger(__name__)


async def publish_one(session: AsyncSession):
    async with session.begin():
        stmt = (
            select(OutboxEvent)
            .where(
                OutboxEvent.published_at.is_(None),
                OutboxEvent.event_type == "user_registered",
            )
            .order_by(OutboxEvent.created_at, OutboxEvent.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        result = await session.execute(stmt)
        event = result.scalar_one_or_none()

        if event is None:
            return False

        await to_thread(
            send_welcome_email.send,
            event_id=str(event.id),
            email=event.payload["email"],
        )
        event.published_at = datetime.now(UTC)
    return True


async def main():
    while True:
        try:
            async with async_session() as session:
                published = await publish_one(session)
        except (OperationalError, ConnectionClosed):
            logger.exception("Не удалось обработать событие")
            await asyncio.sleep(5)
            continue
        if not published:
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
