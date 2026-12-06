from asyncio import to_thread
from uuid import uuid4

from pwdlib import PasswordHash
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from blog_marketplace.auth.api.errors import RegistrationConflict
from blog_marketplace.auth.api.schemas import UserRegisterRequest, UserResponse
from blog_marketplace.auth.infrastructure.models import UserModel
from blog_marketplace.outbox.models import OutboxEvent

password_hasher = PasswordHash.recommended()


async def register_user(
    data: UserRegisterRequest, session: AsyncSession
) -> UserResponse:
    password_hash = await to_thread(
        password_hasher.hash,
        data.password.get_secret_value(),
    )

    user_id = uuid4()
    try:
        async with session.begin():
            session.add(
                UserModel(
                    id=user_id,
                    name=data.name,
                    email=data.email,
                    phone=data.phone,
                    password_hash=password_hash,
                )
            )
            session.add(
                OutboxEvent(
                    id=uuid4(),
                    event_type="user_registered",
                    payload={"user_id": str(user_id), "email": data.email},
                )
            )
    except IntegrityError as e:
        if e.orig.sqlstate == "23505" and e.orig.diag.constraint_name in {
            "users_email_key",
            "users_phone_key",
        }:
            raise RegistrationConflict(
                "Пользователь с таким email или телефоном уже существует"
            ) from e
        raise

    return UserResponse(
        id=user_id,
        name=data.name,
        email=data.email,
        phone=data.phone,
    )
