from asyncio import CancelledError
from functools import partial
from io import BytesIO
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import anyio
import pytest
from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy import delete, event, select
from sqlalchemy.exc import IntegrityError

from blog_marketplace.articles.api.schemas import (
    ArticleCreateSchema,
    ArticleUpdateSchema,
)
from blog_marketplace.articles.infrastructure.models import ArticleModel, CategoryModel
from blog_marketplace.articles.infrastructure.storage import ArticleStorage
from blog_marketplace.articles.services.articles import create_article, update_article
from blog_marketplace.articles.services.errors import (
    CategoryNotFound,
    StorageUnavailable,
)
from blog_marketplace.auth.infrastructure.models import UserModel

pytestmark = pytest.mark.anyio
IMAGE_KEY = "articles/cover.png"
OLD_KEY = "articles/original.png"
ARTICLE_ID = UUID(int=1)
OLD_CATEGORY = UUID(int=101)
NEW_CATEGORY = UUID(int=102)


@pytest.fixture
def storage():
    storage = AsyncMock(spec=ArticleStorage)
    storage.upload_image.return_value = IMAGE_KEY
    storage.get_image_url.return_value = "https://images.example.org/cover.png"
    return storage


@pytest.fixture
async def session(sessions):
    async with sessions() as session:
        yield session


@pytest.fixture
async def author_with_category(session):
    author_id = uuid4()
    async with session.begin():
        session.add_all(
            [
                UserModel(
                    id=author_id,
                    name="Alex",
                    email="alex@example.org",
                    phone="+79991234567",
                    password_hash="unused",
                ),
                CategoryModel(id=OLD_CATEGORY, name="Книги"),
            ]
        )
    return author_id


@pytest.fixture
def submit_article(session, storage, author_with_category):
    return partial(
        create_article,
        data=ArticleCreateSchema(
            title="Заголовок", text="Текст", category_id=OLD_CATEGORY
        ),
        image=UploadFile(file=BytesIO(), filename="cover.png"),
        author_id=author_with_category,
        session=session,
        storage=storage,
    )


@pytest.fixture
async def submit_update(session, storage, author_with_category):
    async with session.begin():
        session.add(CategoryModel(id=NEW_CATEGORY, name="Техника"))
        session.add(
            ArticleModel(
                id=ARTICLE_ID,
                author_id=author_with_category,
                category_id=OLD_CATEGORY,
                title="Исходная статья",
                text="Текст",
                image_key=OLD_KEY,
            )
        )
    return partial(
        update_article,
        article_id=ARTICLE_ID,
        author_id=author_with_category,
        data=ArticleUpdateSchema(
            title="Правка",
            category_id=NEW_CATEGORY,
            image=UploadFile(file=BytesIO(), filename="cover.png"),
        ),
        session=session,
        storage=storage,
    )


async def assert_update_state(sessions, *, saved=False):
    async with sessions() as observer:
        article = await observer.get(ArticleModel, ARTICLE_ID)
    assert article is not None
    assert article.image_key == (IMAGE_KEY if saved else OLD_KEY)
    assert article.title == ("Правка" if saved else "Исходная статья")
    assert article.category_id == (NEW_CATEGORY if saved else OLD_CATEGORY)


async def test_signing_failure_removes_upload_and_propagates(
    submit_article, storage, session
):
    error = RuntimeError("Cannot sign URL")
    storage.get_image_url.side_effect = error

    with pytest.raises(RuntimeError) as caught:
        await submit_article()

    assert caught.value is error
    storage.get_image_url.assert_awaited_once_with(IMAGE_KEY)
    storage.delete_image.assert_awaited_once_with(IMAGE_KEY)
    assert await session.scalar(select(ArticleModel.id)) is None


async def test_invalid_response_rolls_back_flushed_article(
    submit_article, storage, session
):
    storage.get_image_url.return_value = None

    with pytest.raises(ValidationError) as caught:
        await submit_article()

    assert caught.value.errors()[0]["loc"] == ("image_url",)
    storage.delete_image.assert_awaited_once_with(IMAGE_KEY)
    assert not session.in_transaction()
    assert await session.scalar(select(ArticleModel.id)) is None


async def test_missing_author_does_not_become_category_error(
    submit_article, storage, session
):
    with pytest.raises(IntegrityError) as caught:
        await submit_article(author_id=uuid4())

    assert caught.value.orig.diag.constraint_name == "articles_author_id_fkey"
    storage.delete_image.assert_awaited_once_with(IMAGE_KEY)
    assert await session.scalar(select(ArticleModel.id)) is None


async def test_cancelled_request_finishes_cleanup(submit_article, storage, session):
    deleted = []

    async def cancel_signing(key):
        scope.cancel()
        await anyio.sleep(0)

    async def delete_image(key):
        # An unshielded cleanup would be cancelled here before the delete finishes.
        await anyio.sleep(0)
        deleted.append(key)

    storage.get_image_url.side_effect = cancel_signing
    storage.delete_image.side_effect = delete_image
    with anyio.CancelScope() as scope:
        await submit_article()

    assert scope.cancelled_caught
    assert deleted == [IMAGE_KEY]
    assert await session.scalar(select(ArticleModel.id)) is None


def interrupt_write_commit(session, storage, phase):
    def disconnect(session):
        raise ConnectionError("Lost connection during commit")

    async def upload(image):
        # Only interrupt the write transaction, after the category lookup.
        assert not session.in_transaction()
        event.listen(session.sync_session, phase, disconnect, once=True)
        return IMAGE_KEY

    storage.upload_image.side_effect = upload


@pytest.mark.parametrize(
    ("phase", "saved"), [("before_commit", False), ("after_commit", True)]
)
async def test_uncertain_commit_keeps_image_for_reconciliation(
    submit_article, storage, session, sessions, caplog, phase, saved
):
    interrupt_write_commit(session, storage, phase)
    with pytest.raises(ConnectionError, match="during commit"):
        await submit_article()

    storage.delete_image.assert_not_called()
    assert IMAGE_KEY in caplog.text
    async with sessions() as observer:
        key = await observer.scalar(select(ArticleModel.image_key))
        assert key == (IMAGE_KEY if saved else None)


async def test_update_category_fk_failure_rolls_back_and_removes_new_image(
    submit_update, storage, session, sessions
):
    @event.listens_for(session.sync_session, "before_flush", once=True)
    def remove_category(sync_session, flush_context, instances):
        # The category passed both checks, but disappears just before the UPDATE.
        sync_session.connection().execute(
            delete(CategoryModel).where(CategoryModel.id == NEW_CATEGORY)
        )

    with pytest.raises(CategoryNotFound) as caught:
        await submit_update()

    cause = caught.value.__cause__
    assert isinstance(cause, IntegrityError)
    assert cause.orig.diag.constraint_name == "articles_category_id_fkey"
    storage.delete_image.assert_awaited_once_with(IMAGE_KEY)
    await assert_update_state(sessions)


async def test_update_propagates_unrelated_integrity_error(
    submit_update, storage, session, sessions
):
    @event.listens_for(session.sync_session, "before_flush", once=True)
    def invalidate_author(sync_session, flush_context, instances):
        (article,) = sync_session.dirty
        article.author_id = uuid4()

    with pytest.raises(IntegrityError) as caught:
        await submit_update()

    assert caught.value.orig.diag.constraint_name == "articles_author_id_fkey"
    storage.delete_image.assert_awaited_once_with(IMAGE_KEY)
    await assert_update_state(sessions)


@pytest.mark.parametrize("error_type", [RuntimeError, CancelledError])
async def test_failure_after_update_flush_restores_original(
    submit_update, storage, sessions, error_type
):
    error = error_type("Signing interrupted")
    storage.get_image_url.side_effect = error

    with pytest.raises(error_type) as caught:
        await submit_update()

    assert caught.value is error
    storage.get_image_url.assert_awaited_once_with(IMAGE_KEY)
    storage.delete_image.assert_awaited_once_with(IMAGE_KEY)
    await assert_update_state(sessions)


async def test_failed_text_edit_never_deletes_current_image(
    submit_update, storage, sessions
):
    storage.get_image_url.side_effect = RuntimeError("Cannot sign URL")

    with pytest.raises(RuntimeError, match="Cannot sign URL"):
        await submit_update(data=ArticleUpdateSchema(title="Правка"))

    storage.upload_image.assert_not_called()
    storage.get_image_url.assert_awaited_once_with(OLD_KEY)
    storage.delete_image.assert_not_called()
    await assert_update_state(sessions)


async def test_failed_compensation_does_not_mask_update_error(
    submit_update, storage, sessions, caplog
):
    storage.get_image_url.side_effect = RuntimeError("Cannot sign URL")
    storage.delete_image.side_effect = StorageUnavailable("Cannot delete image")

    with pytest.raises(RuntimeError, match="Cannot sign URL"):
        await submit_update()

    storage.delete_image.assert_awaited_once_with(IMAGE_KEY)
    assert any(
        IMAGE_KEY in record.getMessage()
        and record.exc_info
        and isinstance(record.exc_info[1], StorageUnavailable)
        for record in caplog.records
    )
    await assert_update_state(sessions)


@pytest.mark.parametrize(
    ("phase", "saved"), [("before_commit", False), ("after_commit", True)]
)
async def test_uncertain_update_commit_keeps_both_images(
    submit_update, storage, session, sessions, caplog, phase, saved
):
    interrupt_write_commit(session, storage, phase)
    with pytest.raises(ConnectionError, match="during commit"):
        await submit_update()

    storage.delete_image.assert_not_called()
    assert str(ARTICLE_ID) in caplog.text
    assert OLD_KEY in caplog.text
    assert IMAGE_KEY in caplog.text
    await assert_update_state(sessions, saved=saved)
