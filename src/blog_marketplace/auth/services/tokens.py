from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt

from blog_marketplace.config import JWTSettings

jwt_settings = JWTSettings()


def create_access_token(user_id: UUID) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(user_id),
            "exp": now + timedelta(seconds=jwt_settings.jwt_ttl_seconds),
        },
        jwt_settings.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )


def decode_access_token(token: str) -> UUID:
    payload = jwt.decode(
        token,
        jwt_settings.jwt_secret.get_secret_value(),
        algorithms=["HS256"],
        options={"require": ["sub", "exp"]},
    )

    try:
        return UUID(payload["sub"])
    except ValueError as exc:
        raise jwt.InvalidTokenError("В sub ожидается UUID пользователя") from exc
