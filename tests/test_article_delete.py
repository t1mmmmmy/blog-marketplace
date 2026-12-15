import asyncio
from datetime import UTC, datetime
from functools import partial
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from blog_marketplace.articles.infrastructure.models import (
    ArticleModel,
    CategoryModel,
    DeletedArticleModel,
)
from blog_marketplace.articles.infrastructure.storage import ArticleStorage
from blog_marketplace.articles.services.articles import delete_article
from blog_marketplace.auth.infrastructure.models import UserModel

pytestmark = pytest.mark.anyio

ARTICLE_ID = UUID(int=1)
AUTHOR = UUID(int=201)
CATEGORY = UUID(int=101)
PATH = f"/articles/{ARTICLE_ID}"


@pytest.fixture
async def article(sessions):
    original = {
        "id": ARTICLE_ID,
        "author_id": AUTHOR,
        "category_id": CATEGORY,
        "title": "Как выбрать ноутбук",
        "description": "Сравнение моделей",
        "text": "Яркость экрана",
        "image_key": "articles/original.png",
        "created_at": datetime(2020, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2020, 2, 1, tzinfo=UTC),
    }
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
                CategoryModel(id=CATEGORY, name="Техника"),
            ]
        )
        await session.flush()
        session.add(ArticleModel(**original))
    return original


@pytest.fixture
def author_client(db_client, article):
    from blog_marketplace.auth.services.tokens import create_access_token

    db_client.cookies.set("access_token", create_access_token(article["author_id"]))
    return db_client


def assert_snapshot(row, expected):
    assert row is not None
    assert {field: getattr(row, field) for field in expected} == expected


async def assert_active(sessions, original):
    async with sessions() as session:
        article = await session.get(ArticleModel, original["id"])
        assert_snapshot(article, original)
        assert await session.scalar(select(DeletedArticleModel.id)) is None


async def assert_archived(sessions, original):
    async with sessions() as session:
        assert await session.get(ArticleModel, original["id"]) is None
        result = await session.execute(select(DeletedArticleModel))
        archived = result.scalar_one()
        assert_snapshot(archived, original)
        assert archived.deleted_at.tzinfo is not None
        assert archived.deleted_at > original["updated_at"]
        return archived.deleted_at


async def test_delete_moves_article_to_archive_without_touching_image(
    author_client, article, sessions, monkeypatch
):
    from blog_marketplace.app import app

    storage = AsyncMock(spec=ArticleStorage)
    monkeypatch.setattr(app.state, "storage", storage)
    response = await author_client.delete(PATH)

    assert response.status_code == 204
    assert response.content == b""
    await assert_archived(sessions, article)
    assert not storage.mock_calls


async def test_archive_survives_removal_of_author_and_category(
    author_client, article, sessions
):
    assert (await author_client.delete(PATH)).status_code == 204
    async with sessions.begin() as session:
        await session.execute(delete(CategoryModel).where(CategoryModel.id == CATEGORY))
        await session.execute(delete(UserModel).where(UserModel.id == AUTHOR))

    await assert_archived(sessions, article)


@pytest.mark.parametrize("token", [None, "invalid"])
async def test_delete_requires_login(db_client, article, sessions, s3, token):
    if token is not None:
        db_client.cookies.set("access_token", token)

    response = await db_client.delete(PATH)

    assert response.status_code == 401
    await assert_active(sessions, article)
    s3.delete_object.assert_not_called()


async def test_only_author_can_delete(authenticated_client, article, sessions, s3):
    response = await authenticated_client.delete(PATH)

    assert response.status_code == 403
    await assert_active(sessions, article)
    s3.delete_object.assert_not_called()


@pytest.mark.parametrize(
    ("article_id", "status"),
    [pytest.param(UUID(int=2), 404, id="unknown"), ("invalid", 422)],
)
async def test_unknown_or_invalid_id_keeps_other_articles(
    author_client, article, sessions, s3, article_id, status
):
    response = await author_client.delete(f"/articles/{article_id}")

    assert response.status_code == status
    if status == 422:
        assert response.json()["detail"][0]["loc"] == ["path", "article_id"]
    await assert_active(sessions, article)
    s3.delete_object.assert_not_called()


async def test_repeated_delete_and_patch_cannot_modify_archive(
    author_client, article, sessions, s3, files
):
    assert (await author_client.delete(PATH)).status_code == 204
    deleted_at = await assert_archived(sessions, article)

    repeated = await author_client.delete(PATH)
    edit = await author_client.patch(
        PATH, data={"title": "Правка после удаления"}, files=files
    )

    assert repeated.status_code == edit.status_code == 404
    assert await assert_archived(sessions, article) == deleted_at
    s3.upload_fileobj.assert_not_called()
    s3.delete_object.assert_not_called()


async def test_archived_article_disappears_from_search_category_and_pagination(
    author_client, article, sessions
):
    other_id = uuid4()
    async with sessions.begin() as session:
        category = CategoryModel(id=uuid4(), name="Книги")
        session.add(category)
        await session.flush()
        session.add(
            ArticleModel(
                id=other_id,
                author_id=AUTHOR,
                category_id=category.id,
                title="Классика",
                text="Обзор изданий",
                image_key="articles/book.png",
                created_at=datetime(2019, 1, 1, tzinfo=UTC),
            )
        )

    async def check_page(total, ids, **params):
        response = await author_client.get(
            "/articles", params={"page_size": 1, **params}
        )
        assert response.status_code == 200
        page = response.json()
        assert page["total"] == page["total_pages"] == total
        assert [UUID(item["id"]) for item in page["items"]] == ids

    await check_page(2, [ARTICLE_ID])
    await check_page(1, [ARTICLE_ID], search="ноутбуки")
    await check_page(1, [ARTICLE_ID], category_id=str(CATEGORY))

    assert (await author_client.delete(PATH)).status_code == 204

    await check_page(1, [other_id])
    await check_page(1, [], page_number=2)
    await check_page(0, [], search="ноутбуки")
    await check_page(0, [], category_id=str(CATEGORY))
    await assert_archived(sessions, article)


async def test_archive_insert_failure_preserves_both_records(article, sessions):
    previous = article | {"title": "Старая архивная запись"}
    async with sessions.begin() as session:
        session.add(DeletedArticleModel(**previous))

    async with sessions() as session:
        with pytest.raises(IntegrityError) as caught:
            await delete_article(
                article_id=ARTICLE_ID, author_id=AUTHOR, session=session
            )
        assert caught.value.orig.sqlstate == "23505"
        assert not session.in_transaction()

    async with sessions() as observer:
        live = await observer.get(ArticleModel, ARTICLE_ID)
        archived = await observer.get(DeletedArticleModel, ARTICLE_ID)
        assert_snapshot(live, article)
        assert_snapshot(archived, previous)


async def test_delete_failure_rolls_back_already_flushed_archive(article, sessions):
    # This FK blocks the final DELETE. The outer test transaction removes the table.
    async with sessions.begin() as session:
        await session.execute(
            text("CREATE TABLE delete_guard (article_id UUID REFERENCES articles(id))")
        )
        await session.execute(
            text("INSERT INTO delete_guard VALUES (:id)"), {"id": ARTICLE_ID}
        )

    async with sessions() as session:
        with pytest.raises(IntegrityError) as caught:
            await delete_article(
                article_id=ARTICLE_ID, author_id=AUTHOR, session=session
            )
        assert caught.value.orig.sqlstate == "23503"
        assert not session.in_transaction()

    await assert_active(sessions, article)


async def queue_on_article(sessions, first, second):
    # Hold the row until PostgreSQL confirms both requests are waiting, in order.
    waiting = text("""
        SELECT count(*) FROM pg_stat_activity
        WHERE application_name = current_setting('application_name')
          AND wait_event_type = 'Lock'
    """)
    tasks = []
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        async with sessions.begin() as holder:
            await holder.get(ArticleModel, ARTICLE_ID, with_for_update=True)
            for operation in (first, second):
                task = group.create_task(operation())
                tasks.append(task)
                while True:
                    # A new transaction gets a fresh pg_stat_activity snapshot.
                    async with sessions() as observer:
                        if await observer.scalar(waiting) == len(tasks):
                            break
                    assert not task.done(), (
                        "Request completed without waiting for the row"
                    )
                    await asyncio.sleep(0.01)
    return tasks[0].result(), tasks[1].result()


class TestConcurrentDelete:
    @pytest.fixture
    async def sessions(self, postgres_url, anyio_backend):
        # Override the shared-connection fixture: each request needs a real transaction.
        engine = create_async_engine(
            postgres_url, connect_args={"application_name": f"delete-{uuid4().hex}"}
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            yield factory
        finally:
            try:
                async with factory.begin() as session:
                    for model, key in (
                        (ArticleModel, ARTICLE_ID),
                        (DeletedArticleModel, ARTICLE_ID),
                        (CategoryModel, CATEGORY),
                        (UserModel, AUTHOR),
                    ):
                        await session.execute(delete(model).where(model.id == key))
            finally:
                await engine.dispose()

    async def test_two_deletes_archive_exactly_once(
        self, author_client, article, sessions, s3
    ):
        remove = partial(author_client.delete, PATH)
        first, second = await queue_on_article(sessions, remove, remove)

        assert first.status_code == 204
        assert second.status_code == 404
        await assert_archived(sessions, article)
        s3.delete_object.assert_not_called()

    @pytest.mark.parametrize(
        "patch_first", [True, False], ids=["patch-first", "delete-first"]
    )
    async def test_patch_and_delete_keep_the_archived_image(
        self, author_client, article, sessions, s3, files, patch_first
    ):
        patch = partial(
            author_client.patch,
            PATH,
            data={"title": "Новая версия", "clear_description": "true"},
            files=files,
        )
        remove = partial(author_client.delete, PATH)
        if patch_first:
            edited, deleted = await queue_on_article(sessions, patch, remove)
        else:
            deleted, edited = await queue_on_article(sessions, remove, patch)

        assert deleted.status_code == 204
        s3.upload_fileobj.assert_awaited_once()
        new_key = s3.upload_fileobj.await_args.kwargs["Key"]
        assert new_key != article["image_key"]
        if patch_first:
            assert edited.status_code == 200
            expected = article | {
                "title": "Новая версия",
                "description": None,
                "image_key": new_key,
                "updated_at": datetime.fromisoformat(edited.json()["updated_at"]),
            }
            obsolete = article["image_key"]
        else:
            assert edited.status_code == 404
            expected = article
            obsolete = new_key

        await assert_archived(sessions, expected)
        s3.delete_object.assert_awaited_once_with(Bucket="test-images", Key=obsolete)
