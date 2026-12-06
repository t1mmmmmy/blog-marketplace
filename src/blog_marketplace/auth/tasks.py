import os
import smtplib
from email.message import EmailMessage

import dramatiq
from dramatiq.brokers.rabbitmq import RabbitmqBroker

broker = RabbitmqBroker(
    url=os.environ["RABBITMQ_URL"],
    confirm_delivery=True,
)
dramatiq.set_broker(broker)


@dramatiq.actor
def send_welcome_email(email: str, event_id: str):
    message = EmailMessage()
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = email
    message["Subject"] = "Регистрация прошла успешно"
    message.set_content("Аккаунт успешно создан! Добро пожаловать!")

    with smtplib.SMTP(
        os.environ["SMTP_HOST"], os.environ["SMTP_PORT"], timeout=15
    ) as smtp:
        smtp.send_message(message)
