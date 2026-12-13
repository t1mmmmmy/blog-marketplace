import time
from uuid import UUID, uuid4

import jwt
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from blog_marketplace.auth.infrastructure.models import UserModel
from blog_marketplace.auth.services.passwords import password_hasher
from blog_marketplace.outbox.models import OutboxEvent

pytestmark = pytest.mark.anyio


async def test_register_login_and_me(db_client, sessions, registration):
    response = await db_client.post("/register", json=registration)
    assert response.status_code == 201
    profile = response.json()
    user_id = UUID(profile["id"])
    assert profile == {
        "id": str(user_id),
        "name": "Alex",
        "email": registration["email"],
        "phone": "+79991234567",
    }
    async with sessions() as session:
        user = await session.get(UserModel, user_id)
        assert user.password_hash != registration["password"]
        assert password_hasher.verify(registration["password"], user.password_hash)
        event = (await session.scalars(select(OutboxEvent))).one()
        assert event.event_type == "user_registered"
        assert event.payload == {"user_id": str(user_id), "email": profile["email"]}
        assert event.published_at is None

    login = await db_client.post(
        "/login", json={k: registration[k] for k in ("email", "password")}
    )
    assert login.status_code == 200
    assert login.json() == profile
    cookie = login.headers["set-cookie"].lower()
    for attribute in (
        "access_token=",
        "httponly",
        "secure",
        "samesite=lax",
        "max-age=1800",
        "path=/",
    ):
        assert attribute in cookie
    me = await db_client.get("/me")
    assert me.status_code == 200
    assert me.json() == {"id": str(user_id)}


@pytest.mark.parametrize(
    "changed", [{"email": "other@example.org"}, {"phone": "+79991234568"}]
)
async def test_duplicate_registration_is_atomic(
    db_client, sessions, registration, changed
):
    assert (await db_client.post("/register", json=registration)).status_code == 201
    duplicate = await db_client.post("/register", json=registration | changed)
    assert duplicate.status_code == 409
    async with sessions() as session:
        for model in (UserModel, OutboxEvent):
            assert await session.scalar(select(func.count()).select_from(model)) == 1


async def test_outbox_insert_failure_rolls_back_registration(
    db_client, sessions, registration
):
    async with sessions.begin() as session:
        await session.execute(text("ALTER TABLE outbox_events ADD CHECK (false)"))

    with pytest.raises(IntegrityError) as failure:
        await db_client.post("/register", json=registration)
    assert failure.value.orig.sqlstate == "23514"  # PostgreSQL check violation
    async with sessions() as session:
        for model in (UserModel, OutboxEvent):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


async def test_invalid_credentials(db_client, registration):
    assert (await db_client.post("/register", json=registration)).status_code == 201
    for email in (registration["email"], "unknown@example.org"):
        response = await db_client.post(
            "/login", json={"email": email, "password": "incorrect"}
        )
        assert response.status_code == 401
        assert "set-cookie" not in response.headers
        assert response.json() == {"detail": "Неверный email или пароль"}


def validation_errors(response, *passwords):
    assert response.status_code == 422
    for password in passwords:
        assert password not in response.text
    body = response.json()
    assert set(body) == {"detail"}
    assert body["detail"]
    for error in body["detail"]:
        assert set(error) == {"loc", "msg", "type"}
        assert error["msg"] and error["type"]
    return body["detail"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "  "),
        ("email", "broken"),
        ("phone", "x"),
        ("phone", "123"),
        ("password", "pS5!!"),
        ("password", "x" * 65),
        ("password_confirmation", "cF9!!"),
    ],
)
async def test_invalid_registration(client, registration, field, value):
    payload = registration | {field: value}
    response = await client.post("/register", json=payload)
    (error,) = validation_errors(
        response, payload["password"], payload["password_confirmation"]
    )
    assert error["loc"] == ["body", field]


async def test_password_mismatch_hides_both_passwords(client, registration):
    payload = registration | {"password_confirmation": "different-password"}
    response = await client.post("/register", json=payload)
    (error,) = validation_errors(
        response, payload["password"], payload["password_confirmation"]
    )
    assert error["loc"] == ["body"]
    assert "Пароли не совпадают" in error["msg"]


async def test_registration_returns_all_invalid_fields(client, registration):
    payload = registration | {"name": " ", "email": "broken", "phone": "x"}
    response = await client.post("/register", json=payload)
    errors = validation_errors(response, payload["password"])
    assert {tuple(error["loc"]) for error in errors} == {
        ("body", "name"),
        ("body", "email"),
        ("body", "phone"),
    }


async def test_missing_login_email_does_not_expose_password(client, registration):
    password = registration["password"]
    response = await client.post("/login", json={"password": password})
    (error,) = validation_errors(response, password)
    assert error["loc"] == ["body", "email"]
    assert error["type"] == "missing"


async def test_malformed_json_does_not_echo_password(client):
    response = await client.post(
        "/register",
        content='{"password": "unparsed-password",',
        headers={"content-type": "application/json"},
    )
    (error,) = validation_errors(response, "unparsed-password")
    assert error["type"] == "json_invalid"


@pytest.mark.parametrize("path", ["/docs", "/openapi.json", "/redoc"])
async def test_public_documentation(client, path):
    assert (await client.get(path)).status_code == 200


@pytest.mark.parametrize(
    "case",
    [
        "absent",
        "malformed",
        "expired",
        "foreign_key",
        "missing_exp",
        "missing_sub",
        "invalid_uuid",
    ],
)
async def test_reject_invalid_cookie(client, case):
    from blog_marketplace.auth.services.tokens import jwt_settings

    claims = {"sub": str(uuid4()), "exp": int(time.time()) + 600}
    key = jwt_settings.jwt_secret.get_secret_value()
    if case == "expired":
        claims["exp"] = 1
    elif case == "foreign_key":
        key = "another-signing-key-for-this-test-only"
    elif case == "missing_exp":
        del claims["exp"]
    elif case == "missing_sub":
        del claims["sub"]
    elif case == "invalid_uuid":
        claims["sub"] = "invalid"
    if case != "absent":
        token = (
            "malformed"
            if case == "malformed"
            else jwt.encode(claims, key, algorithm="HS256")
        )
        client.cookies.set("access_token", token)
    assert (await client.get("/me")).status_code == 401
