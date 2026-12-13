from functools import partial
from io import BytesIO
from unittest.mock import AsyncMock
from uuid import uuid4

import anyio
import pytest
from fastapi import UploadFile
from pydantic import ValidationError
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from blog_marketplace.articles.api.schemas import ArticleCreateSchema
from blog_marketplace.articles.infrastructure.models import ArticleModel, CategoryModel
from blog_marketplace.articles.infrastructure.storage import ArticleStorage
from blog_marketplace.articles.services.articles import create_article
from blog_marketplace.auth.infrastructure.models import UserModel

pytestmark = pytest.mark.anyio
IMAGE_KEY = "articles/cover.png"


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
async def submit_article(session, storage):
    author_id, category_id = uuid4(), uuid4()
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
                CategoryModel(id=category_id, name="Книги"),
            ]
        )
    return partial(
        create_article,
        data=ArticleCreateSchema(
            title="Заголовок", text="Текст", category_id=category_id
        ),
        image=UploadFile(file=BytesIO(), filename="cover.png"),
        author_id=author_id,
        session=session,
        storage=storage,
    )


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


@pytest.mark.parametrize(
    ("phase", "saved"), [("before_commit", False), ("after_commit", True)]
)
async def test_uncertain_commit_keeps_image_for_reconciliation(
    submit_article, storage, session, sessions, caplog, phase, saved
):
    def disconnect(session):
        raise ConnectionError("Lost connection during commit")

    async def upload(image):
        # Only interrupt the write transaction, after the category lookup.
        assert not session.in_transaction()
        event.listen(session.sync_session, phase, disconnect, once=True)
        return IMAGE_KEY

    storage.upload_image.side_effect = upload
    with pytest.raises(ConnectionError, match="during commit"):
        await submit_article()

    storage.delete_image.assert_not_called()
    assert IMAGE_KEY in caplog.text
    async with sessions() as observer:
        key = await observer.scalar(select(ArticleModel.image_key))
        assert key == (IMAGE_KEY if saved else None)
