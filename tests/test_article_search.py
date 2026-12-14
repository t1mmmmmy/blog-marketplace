from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import inspect, select

from blog_marketplace.articles.infrastructure.models import ArticleModel, CategoryModel
from blog_marketplace.auth.infrastructure.models import UserModel

pytestmark = pytest.mark.anyio

TECH = UUID(int=101)
BAGS = UUID(int=102)


@pytest.fixture
async def search_client(authenticated_client, sessions):
    async with sessions.begin() as session:
        author_id = (await session.scalars(select(UserModel.id))).one()
        session.add_all(
            [
                CategoryModel(id=TECH, name="Техника"),
                CategoryModel(id=BAGS, name="Сумки"),
            ]
        )
        await session.flush()

        # Newer matches in the description and body must rank below older titles.
        # Articles 2 and 3 tie on rank and date across a page boundary.
        for number, day, category, title, description, body in [
            (1, 2, TECH, "Игровой ноутбук", None, "Выбор видеокарты"),
            (2, 1, TECH, "Ноутбук для работы", None, "Включаем игровой режим"),
            (3, 1, TECH, "Тонкий ноутбук", None, "Обзор моделей"),
            (4, 3, TECH, "Для студентов", "Ноутбуки для учёбы", "Сравнение цен"),
            (5, 4, TECH, "Мониторы", None, "Как подключить ноутбук"),
            (6, 5, BAGS, "Ноутбук в дороге", None, "Защитный чехол"),
            (7, 6, TECH, "Выбор планшета", None, "Яркий экран"),
            (8, 7, TECH, "Игровой компьютер", None, "Яркий матовый экран"),
        ]:
            session.add(
                ArticleModel(
                    id=UUID(int=number),
                    author_id=author_id,
                    category_id=category,
                    title=title,
                    description=description,
                    text=body,
                    image_key=f"articles/{number}.png",
                    created_at=datetime(2026, 1, day, tzinfo=UTC),
                )
            )
    return authenticated_client


async def search(client, query, **params):
    response = await client.get("/articles", params={"search": query, **params})
    assert response.status_code == 200
    page = response.json()
    assert page["page_number"] == params.get("page_number", 1)
    assert page["page_size"] == params.get("page_size", 9)
    for item in page["items"]:
        assert "search_vector" not in item
        assert "image_key" not in item
    return page


def article_ids(page):
    return [UUID(item["id"]).int for item in page["items"]]


async def test_search_vector_has_gin_index(sessions):
    async with sessions() as session:
        connection = await session.connection()
        indexes = await connection.run_sync(
            lambda conn: inspect(conn).get_indexes("articles")
        )

    assert any(
        index["column_names"] == ["search_vector"]
        and index["dialect_options"].get("postgresql_using") == "gin"
        for index in indexes
    )


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("ноутбук", id="base-form"),
        pytest.param("  НОУТБУКАМИ  ", id="inflected-uppercase-with-spaces"),
    ],
)
async def test_search_ranks_title_above_description_and_body(search_client, query):
    page = await search(search_client, query)
    assert article_ids(page) == [6, 1, 3, 2, 4, 5]
    assert page["total"] == 6
    assert page["total_pages"] == 1


async def test_search_ranks_closer_terms_above_newer_matches(search_client):
    page = await search(search_client, "яркий экран")
    assert article_ids(page) == [7, 8]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param("игровой ноутбук", [1, 2], id="all-words-across-fields"),
        pytest.param('"игровой ноутбук"', [1], id="phrase"),
        pytest.param("ноутбук -игровой", [6, 3, 4, 5], id="exclude"),
        pytest.param("ноутбук OR планшет", [7, 6, 1, 3, 2, 4, 5], id="or"),
    ],
)
async def test_websearch_operators(search_client, query, expected):
    page = await search(search_client, query)
    assert article_ids(page) == expected
    assert page["total"] == len(expected)


async def test_search_filters_by_category_before_paginating(search_client):
    for number, expected in enumerate([[1, 3], [2, 4], [5], []], start=1):
        page = await search(
            search_client,
            "ноутбук",
            category_id=str(TECH),
            page_number=number,
            page_size=2,
        )
        assert article_ids(page) == expected
        assert page["total"] == 5
        assert page["total_pages"] == 3
        assert all(item["category_id"] == str(TECH) for item in page["items"])

    other = await search(search_client, "ноутбук", category_id=str(BAGS))
    assert article_ids(other) == [6]
    assert other["total"] == other["total_pages"] == 1


async def test_search_with_matches_only_outside_category(search_client):
    page = await search(search_client, "планшет", category_id=str(BAGS))
    assert page["items"] == []
    assert page["total"] == page["total_pages"] == 0


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("холодильник", id="no-match"),
        pytest.param("и в на", id="stop-words"),
        pytest.param("ноут", id="partial-word"),
        pytest.param("я", id="min-length"),
        pytest.param("я" * 200, id="max-length"),
    ],
)
async def test_search_without_matches_returns_empty_page(search_client, query):
    page = await search(search_client, query)
    assert page["items"] == []
    assert page["total"] == page["total_pages"] == 0
