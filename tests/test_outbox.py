from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import select

from blog_marketplace.outbox.models import OutboxEvent


@pytest.mark.anyio
async def test_publish_retries_then_skips_published_event(sessions, monkeypatch):
    from blog_marketplace.outbox.publisher import publish_one, send_welcome_email

    event_id = uuid4()
    email = "alex@example.org"
    async with sessions.begin() as session:
        session.add(
            OutboxEvent(
                id=event_id, event_type="user_registered", payload={"email": email}
            )
        )
        session.add(OutboxEvent(id=uuid4(), event_type="other", payload={}))

    send = Mock(side_effect=ConnectionError("broker unavailable"))
    monkeypatch.setattr(send_welcome_email, "send", send)
    async with sessions() as session:
        with pytest.raises(ConnectionError):
            await publish_one(session)
    async with sessions() as session:
        assert (await session.get(OutboxEvent, event_id)).published_at is None

    send.reset_mock(side_effect=True)
    async with sessions() as session:
        assert await publish_one(session) is True
        assert await publish_one(session) is False
        published = (
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.published_at.is_not(None))
            )
        ).all()
        assert [event.id for event in published] == [event_id]
    send.assert_called_once_with(event_id=str(event_id), email=email)


def test_worker_sends_welcome_email(monkeypatch):
    from blog_marketplace.auth import tasks

    smtp = MagicMock()
    monkeypatch.setattr(tasks.smtplib, "SMTP", smtp)
    monkeypatch.setenv("SMTP_HOST", "test-mail")
    monkeypatch.setenv("SMTP_PORT", "1025")
    monkeypatch.setenv("SMTP_FROM", "blog@example.org")
    tasks.send_welcome_email("alex@example.org", str(uuid4()))
    smtp.assert_called_once_with("test-mail", "1025", timeout=15)
    send = smtp.return_value.__enter__.return_value.send_message
    send.assert_called_once()
    message = send.call_args.args[0]
    assert message["To"] == "alex@example.org"
    assert message["From"] == "blog@example.org"
    assert message["Subject"] == "Регистрация прошла успешно"
    assert "Аккаунт успешно создан" in message.get_content()
