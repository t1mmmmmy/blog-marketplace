from asyncio import to_thread

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from blog_marketplace.auth.api.errors import InvalidCredentials
from blog_marketplace.auth.api.schemas import UserLoginRequest, UserResponse
from blog_marketplace.auth.infrastructure.models import UserModel
from blog_marketplace.auth.services.passwords import password_hasher

# Проверяем хеш даже для неизвестного email, чтобы время ответа было сопоставимым.
_dummy_hash = password_hasher.hash("dummy-password")


async def login(data: UserLoginRequest, session: AsyncSession) -> UserResponse:
    user = await session.scalar(select(UserModel).where(UserModel.email == data.email))
    password_matches = await to_thread(
        password_hasher.verify,
        data.password.get_secret_value(),
        user.password_hash if user is not None else _dummy_hash,
    )
    if user is None or not password_matches:
        raise InvalidCredentials("Неверный email или пароль")

    return UserResponse.model_validate(user, from_attributes=True)
