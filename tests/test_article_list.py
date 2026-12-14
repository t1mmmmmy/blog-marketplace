from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest

from blog_marketplace.articles.infrastructure.models import ArticleModel, CategoryModel
from blog_marketplace.auth.infrastructure.models import UserModel

pytestmark = pytest.mark.anyio

BOOKS = UUID(int=101)
TECH = UUID(int=102)
EMPTY = UUID(int=103)
AUTHOR = UUID(int=201)
PUBLISHED = datetime(2026, 1, 1, 12, tzinfo=UTC)


@pytest.fixture
async def articles_client(authenticated_client, sessions):
    async with sessions.begin() as session:
        session.add_all(
            [
                UserModel(
                    id=AUTHOR,
                    name="Автор",
                    email="author@example.org",
                    phone="+79990001122",
                    password_hash="unused",
                ),
                CategoryModel(id=BOOKS, name="Книги"),
                CategoryModel(id=TECH, name="Техника"),
                CategoryModel(id=EMPTY, name="Спорт"),
            ]
        )
        await session.flush()

        # Books 3 and 5 share a timestamp across the boundary of two pages.
        for number, category, age in [
            (1, BOOKS, 0),
            (2, TECH, 1),
            (3, BOOKS, 2),
            (4, TECH, 3),
            (5, BOOKS, 2),
            (6, TECH, 4),
            (7, BOOKS, 5),
            (8, TECH, 6),
            (9, BOOKS, 7),
            (10, TECH, 8),
            (11, TECH, 9),
        ]:
            session.add(
                ArticleModel(
                    id=UUID(int=number),
                    author_id=AUTHOR,
                    category_id=category,
                    title=f"Статья {number}",
                    text=f"Текст {number}",
                    description=None if number == 1 else f"Описание {number}",
                    image_key=f"articles/{number}.png",
                    created_at=PUBLISHED - timedelta(hours=age),
                    updated_at=PUBLISHED + timedelta(hours=number),
                )
            )
    return authenticated_client


async def get_page(client, **params):
    response = await client.get("/articles", params=params)
    assert response.status_code == 200
    page = response.json()
    assert page["page_number"] == params.get("page_number", 1)
    assert page["page_size"] == params.get("page_size", 9)
    return page


def article_ids(page):
    return [UUID(item["id"]).int for item in page["items"]]


@pytest.mark.parametrize("token", [None, "invalid"])
async def test_article_list_requires_login(client, token):
    if token is not None:
        client.cookies.set("access_token", token)
    response = await client.get("/articles")
    assert response.status_code == 401


async def test_empty_article_list(authenticated_client):
    page = await get_page(authenticated_client)
    assert page == {
        "items": [],
        "total": 0,
        "page_number": 1,
        "page_size": 9,
        "total_pages": 0,
    }


async def test_default_pages_include_all_categories_newest_first(articles_client):
    first = await get_page(articles_client)
    second = await get_page(articles_client, page_number=2)

    assert first["total"] == second["total"] == 11
    assert first["total_pages"] == second["total_pages"] == 2
    assert article_ids(first) == [1, 2, 5, 3, 4, 6, 7, 8, 9]
    assert article_ids(second) == [10, 11]


async def test_article_list_returns_public_fields_and_signed_urls(articles_client):
    page = await get_page(articles_client, page_size=2)
    first, second = page["items"]
    assert first["author_id"] == str(AUTHOR)
    assert first["category_id"] == str(BOOKS)
    assert first["title"] == "Статья 1"
    assert first["text"] == "Текст 1"
    assert first["description"] is None
    assert second["description"] == "Описание 2"
    assert datetime.fromisoformat(first["created_at"]) == PUBLISHED
    assert datetime.fromisoformat(first["updated_at"]) == PUBLISHED + timedelta(hours=1)
    for number, item in enumerate(page["items"], start=1):
        assert "image_key" not in item
        url = urlsplit(item["image_url"])
        assert url.netloc == "images.example.org"
        assert url.path == f"/test-images/articles/{number}.png"
        assert parse_qs(url.query)["X-Amz-Signature"][0]


async def test_category_filter_applies_before_count_and_pagination(articles_client):
    for number, expected in enumerate([[1, 5], [3, 7], [9], []], start=1):
        page = await get_page(
            articles_client, category_id=str(BOOKS), page_number=number, page_size=2
        )
        assert page["total"] == 5
        assert page["total_pages"] == 3
        assert article_ids(page) == expected
        assert all(item["category_id"] == str(BOOKS) for item in page["items"])


async def test_exact_multiple_has_no_extra_page(articles_client):
    params = {"category_id": str(TECH), "page_size": 3}
    last = await get_page(articles_client, page_number=2, **params)
    beyond = await get_page(articles_client, page_number=3, **params)
    assert last["total"] == beyond["total"] == 6
    assert last["total_pages"] == beyond["total_pages"] == 2
    assert article_ids(last) == [8, 10, 11]
    assert beyond["items"] == []


@pytest.mark.parametrize("category_id", [EMPTY, uuid4()], ids=["empty", "unknown"])
async def test_category_without_articles_returns_empty_page(
    articles_client, category_id
):
    page = await get_page(articles_client, category_id=str(category_id))
    assert page["items"] == []
    assert page["total"] == page["total_pages"] == 0


async def test_page_size_boundaries(articles_client):
    single = await get_page(articles_client, page_number=2, page_size=1)
    assert article_ids(single) == [2]
    assert single["total_pages"] == 11

    large = await get_page(articles_client, page_size=50)
    assert len(large["items"]) == large["total"] == 11
    assert large["total_pages"] == 1


@pytest.mark.parametrize(
    ("field", "value", "error_type"),
    [
        ("page_number", 0, "greater_than_equal"),
        ("page_number", -1, "greater_than_equal"),
        ("page_number", "abc", "int_parsing"),
        ("page_size", 0, "greater_than_equal"),
        ("page_size", 51, "less_than_equal"),
        ("page_size", "abc", "int_parsing"),
        ("category_id", "not-a-uuid", "uuid_parsing"),
        pytest.param("search", "", "string_too_short", id="empty-search"),
        pytest.param("search", " \t ", "string_too_short", id="blank-search"),
        pytest.param("search", "я" * 201, "string_too_long", id="long-search"),
        pytest.param(
            "search", "ноут\x00бук", "string_pattern_mismatch", id="nul-search"
        ),
        ("page", 2, "extra_forbidden"),
    ],
)
async def test_invalid_article_query(authenticated_client, field, value, error_type):
    response = await authenticated_client.get("/articles", params={field: value})
    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert set(error) == {"loc", "msg", "type"}
    assert error["loc"] == ["query", field]
    assert error["type"] == error_type
