from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from blog_marketplace.articles.api.schemas import CategoryCreateSchema
from blog_marketplace.articles.services import categories
from blog_marketplace.articles.services.errors import CategoryConflict

pytestmark = pytest.mark.anyio


@pytest.fixture
async def authenticated_client(db_client, registration):
    profile = await db_client.post("/register", json=registration)
    assert profile.status_code == 201
    credentials = {key: registration[key] for key in ("email", "password")}
    login = await db_client.post("/login", json=credentials)
    assert login.status_code == 200
    return db_client


async def post_category(client, name):
    response = await client.post("/categories", json={"name": name})
    assert response.status_code == 201
    category = response.json()
    category_id = UUID(category["id"])
    assert category == {"id": str(category_id), "name": name.strip()}
    return category


async def test_categories_require_login(client):
    assert (await client.get("/categories")).status_code == 401
    assert (await client.get(f"/categories/{uuid4()}")).status_code == 401
    response = await client.post("/categories", json={"name": "Книги"})
    assert response.status_code == 401


async def test_create_list_and_get_categories(authenticated_client):
    client = authenticated_client
    empty = await client.get("/categories")
    assert empty.status_code == 200
    assert empty.json() == []

    electronics = await post_category(client, "  Электроника  ")
    books = await post_category(client, "Книги")

    listing = await client.get("/categories")
    assert listing.status_code == 200
    assert listing.json() == [books, electronics]
    for category in (books, electronics):
        detail = await client.get(f"/categories/{category['id']}")
        assert detail.status_code == 200
        assert detail.json() == category


async def test_unknown_category_returns_404(authenticated_client):
    response = await authenticated_client.get(f"/categories/{uuid4()}")
    assert response.status_code == 404


async def test_invalid_category_id_returns_path_error(authenticated_client):
    response = await authenticated_client.get("/categories/not-a-uuid")
    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert set(error) == {"loc", "msg", "type"}
    assert error["loc"] == ["path", "category_id"]
    assert error["type"] == "uuid_parsing"


@pytest.mark.parametrize("payload", [{}, {"name": ""}, {"name": "  \t "}])
async def test_invalid_category_name(authenticated_client, payload):
    response = await authenticated_client.post("/categories", json=payload)
    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body", "name"]
    assert (await authenticated_client.get("/categories")).json() == []


async def test_duplicate_category_name_is_case_insensitive(authenticated_client):
    client = authenticated_client
    original = await post_category(client, "Электроника")
    for name in ("Электроника", "электроника", "  ЭЛЕКТРОНИКА  "):
        duplicate = await client.post("/categories", json={"name": name})
        assert duplicate.status_code == 409
        assert duplicate.json() == {"detail": "Такая категория уже есть"}
    assert (await client.get("/categories")).json() == [original]


async def test_duplicate_preserves_error_chain_and_rolls_back(sessions):
    from blog_marketplace.articles.api.router import create_new_category

    async with sessions() as session:
        await create_new_category(CategoryCreateSchema(name="Книги"), session)
        with pytest.raises(HTTPException) as failure:
            await create_new_category(CategoryCreateSchema(name="книги"), session)

        assert failure.value.status_code == 409
        conflict = failure.value.__cause__
        assert isinstance(conflict, CategoryConflict)
        original = conflict.__cause__
        assert isinstance(original, IntegrityError)
        assert original.orig.sqlstate == "23505"
        assert original.orig.diag.constraint_name == "ix_categories_lower_name"

        # A failed insert must leave the same session usable for the next write.
        await create_new_category(CategoryCreateSchema(name="Одежда"), session)


async def test_duplicate_id_is_not_a_name_conflict(sessions, monkeypatch):
    async with sessions() as session:
        first = await categories.create_category(
            CategoryCreateSchema(name="Книги"), session
        )
        monkeypatch.setattr(categories, "uuid4", lambda: first.id)
        with pytest.raises(IntegrityError) as failure:
            await categories.create_category(CategoryCreateSchema(name="Игры"), session)

        assert failure.value.orig.sqlstate == "23505"
        assert failure.value.orig.diag.constraint_name == "categories_pkey"
