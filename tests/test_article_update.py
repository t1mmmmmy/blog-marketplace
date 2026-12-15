from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from botocore.exceptions import EndpointConnectionError
from sqlalchemy import delete, select, update

from blog_marketplace.articles.infrastructure.models import ArticleModel, CategoryModel
from blog_marketplace.articles.services.errors import StorageUnavailable
from blog_marketplace.auth.infrastructure.models import UserModel

pytestmark = pytest.mark.anyio

ARTICLE_ID = UUID(int=1)
PATH = f"/articles/{ARTICLE_ID}"
BOOKS = UUID(int=101)
TECH = UUID(int=102)
OTHER_AUTHOR = UUID(int=201)


@pytest.fixture
async def article(authenticated_client, sessions):
    async with sessions.begin() as session:
        author_id = (await session.scalars(select(UserModel.id))).one()
        session.add_all(
            [
                UserModel(
                    id=OTHER_AUTHOR,
                    name="Другой автор",
                    email="other@example.org",
                    phone="+79990001122",
                    password_hash="unused",
                ),
                CategoryModel(id=BOOKS, name="Книги"),
                CategoryModel(id=TECH, name="Техника"),
            ]
        )
        await session.flush()
        # PostgreSQL now() is constant within the outer test transaction.
        original = ArticleModel(
            id=ARTICLE_ID,
            author_id=author_id,
            category_id=BOOKS,
            title="Выбор книги",
            description="Краткий обзор",
            text="Сравнение изданий",
            image_key="articles/original.png",
            created_at=datetime(2020, 1, 1, tzinfo=UTC),
            updated_at=datetime(2020, 1, 2, tzinfo=UTC),
        )
        session.add(original)
    return original


async def assert_saved(sessions, original, **changes):
    async with sessions() as session:
        saved = await session.get(ArticleModel, original.id)
    assert saved is not None
    for field in ("title", "text", "description", "image_key", "category_id"):
        expected = changes.get(field, getattr(original, field))
        assert getattr(saved, field) == expected, field
    assert saved.author_id == original.author_id
    assert saved.created_at == original.created_at
    if changes:
        assert saved.updated_at > original.updated_at
    else:
        assert saved.updated_at == original.updated_at
    return saved


def assert_article_response(response, saved):
    assert response.status_code == 200
    body = response.json()
    url = urlsplit(body.pop("image_url"))
    assert url.netloc == "images.example.org"
    assert url.path == f"/test-images/{saved.image_key}"
    assert parse_qs(url.query)["X-Amz-Signature"][0]
    assert datetime.fromisoformat(body.pop("created_at")) == saved.created_at
    assert datetime.fromisoformat(body.pop("updated_at")) == saved.updated_at
    assert body == {
        "id": str(saved.id),
        "author_id": str(saved.author_id),
        "category_id": str(saved.category_id),
        "title": saved.title,
        "text": saved.text,
        "description": saved.description,
    }


@pytest.mark.parametrize(
    ("fields", "changes"),
    [
        pytest.param(
            {"title": " Новое название "}, {"title": "Новое название"}, id="title"
        ),
        pytest.param({"clear_description": "true"}, {"description": None}, id="clear"),
        pytest.param({"category_id": str(TECH)}, {"category_id": TECH}, id="category"),
    ],
)
async def test_patch_only_changes_supplied_fields(
    authenticated_client, article, sessions, s3, fields, changes
):
    form = {name: (None, value) for name, value in fields.items()}
    response = await authenticated_client.patch(PATH, files=form)

    saved = await assert_saved(sessions, article, **changes)
    assert_article_response(response, saved)
    s3.upload_fileobj.assert_not_called()
    s3.delete_object.assert_not_called()


@pytest.mark.parametrize(
    ("fields", "changes"),
    [
        pytest.param({}, {}, id="image-only"),
        pytest.param(
            {
                "text": " Новый текст ",
                "description": " Аннотация ",
                "category_id": str(TECH),
            },
            {"text": "Новый текст", "description": "Аннотация", "category_id": TECH},
            id="image-and-fields",
        ),
    ],
)
async def test_patch_replaces_image(
    authenticated_client, article, sessions, s3, files, fields, changes
):
    response = await authenticated_client.patch(PATH, data=fields, files=files)

    s3.upload_fileobj.assert_awaited_once()
    upload = s3.upload_fileobj.await_args.kwargs
    assert upload["Bucket"] == "test-images"
    assert upload["Fileobj"].getvalue() == files["image"][1]
    assert upload["Key"] != article.image_key
    saved = await assert_saved(sessions, article, image_key=upload["Key"], **changes)
    assert_article_response(response, saved)
    s3.delete_object.assert_awaited_once_with(
        Bucket="test-images", Key=article.image_key
    )


async def test_patch_requires_login(client, s3, files):
    response = await client.patch(PATH, files=files)
    assert response.status_code == 401
    s3.upload_fileobj.assert_not_called()
    s3.delete_object.assert_not_called()


@pytest.mark.parametrize("with_image", [False, True])
@pytest.mark.parametrize(
    ("case", "status"),
    [
        ("other-author", 403),
        ("missing-article", 404),
        ("missing-category", 404),
        ("invalid-id", 422),
    ],
)
async def test_rejected_patch_skips_storage(
    authenticated_client, article, sessions, s3, files, with_image, case, status
):
    from blog_marketplace.auth.services.tokens import create_access_token

    path = PATH
    fields = {"title": "Попытка правки"}
    if case == "other-author":
        authenticated_client.cookies.clear()
        authenticated_client.cookies.set(
            "access_token", create_access_token(OTHER_AUTHOR)
        )
    elif case == "missing-article":
        path = f"/articles/{uuid4()}"
    elif case == "invalid-id":
        path = "/articles/not-a-uuid"
    else:
        fields["category_id"] = str(uuid4())

    response = await authenticated_client.patch(
        path, data=fields, files=files if with_image else None
    )

    assert response.status_code == status
    if case == "invalid-id":
        assert response.json()["detail"][0]["loc"] == ["path", "article_id"]
    await assert_saved(sessions, article)
    s3.upload_fileobj.assert_not_called()
    s3.delete_object.assert_not_called()


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({}, id="empty"),
        pytest.param({"clear_description": "false"}, id="nothing-to-clear"),
        pytest.param(
            {"description": "Текст", "clear_description": "true"}, id="conflict"
        ),
        pytest.param({"title": "   "}, id="blank-title"),
        pytest.param({"text": "a\x00b"}, id="null-byte"),
        pytest.param({"category_id": "invalid"}, id="bad-category-id"),
        pytest.param(
            {"title": "Текст", "author_id": str(OTHER_AUTHOR)}, id="change-author"
        ),
        pytest.param({"title": "Текст", "image_key": "other.png"}, id="inject-key"),
    ],
)
async def test_invalid_patch_does_not_change_article(
    authenticated_client, article, sessions, s3, fields
):
    response = await authenticated_client.patch(PATH, data=fields)

    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert set(error) == {"loc", "msg", "type"}
    assert error["loc"][0] == "body"
    await assert_saved(sessions, article)
    s3.upload_fileobj.assert_not_called()
    s3.delete_object.assert_not_called()


@pytest.mark.parametrize(("size", "status"), [(10, 422), (5 * 1024 * 1024 + 1, 413)])
async def test_bad_replacement_rejects_entire_patch(
    authenticated_client, article, sessions, s3, size, status
):
    response = await authenticated_client.patch(
        PATH,
        data={"title": "Не сохранять"},
        files={"image": ("bad.png", b"x" * size, "image/png")},
    )
    assert response.status_code == status
    await assert_saved(sessions, article)
    s3.upload_fileobj.assert_not_called()
    s3.delete_object.assert_not_called()


async def test_upload_outage_keeps_original_and_logs_uncertain_key(
    authenticated_client, article, sessions, s3, files, caplog
):
    s3.upload_fileobj.side_effect = EndpointConnectionError(
        endpoint_url="http://private-minio:9000"
    )

    response = await authenticated_client.patch(
        PATH, data={"clear_description": "true"}, files=files
    )

    assert response.status_code == 503
    assert "временно недоступно" in response.json()["detail"]
    assert "private-minio" not in response.text
    s3.upload_fileobj.assert_awaited_once()
    key = s3.upload_fileobj.await_args.kwargs["Key"]
    assert key in caplog.text
    assert key not in response.text
    s3.delete_object.assert_not_called()
    await assert_saved(sessions, article)


async def test_failed_old_image_cleanup_preserves_successful_patch(
    authenticated_client, article, sessions, s3, files, caplog
):
    s3.delete_object.side_effect = EndpointConnectionError(
        endpoint_url="http://minio:9000"
    )

    response = await authenticated_client.patch(PATH, files=files)

    new_key = s3.upload_fileobj.await_args.kwargs["Key"]
    saved = await assert_saved(sessions, article, image_key=new_key)
    assert_article_response(response, saved)
    s3.delete_object.assert_awaited_once_with(
        Bucket="test-images", Key=article.image_key
    )
    assert any(
        article.image_key in record.getMessage()
        and record.exc_info
        and isinstance(record.exc_info[1], StorageUnavailable)
        for record in caplog.records
    )


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ("article-deleted", 404),
        ("owner-changed", 403),
        ("category-deleted", 404),
    ],
)
async def test_patch_rechecks_access_and_category_after_upload(
    authenticated_client, article, sessions, s3, files, change, status
):
    async def concurrent_edit(**kwargs):
        async with sessions.begin() as session:
            if change == "article-deleted":
                await session.execute(
                    delete(ArticleModel).where(ArticleModel.id == ARTICLE_ID)
                )
            elif change == "owner-changed":
                current = await session.get(ArticleModel, ARTICLE_ID)
                current.author_id = OTHER_AUTHOR
            else:
                await session.execute(
                    delete(CategoryModel).where(CategoryModel.id == TECH)
                )

    s3.upload_fileobj.side_effect = concurrent_edit
    response = await authenticated_client.patch(
        PATH, data={"category_id": str(TECH), "title": "Не сохранять"}, files=files
    )

    assert response.status_code == status
    s3.upload_fileobj.assert_awaited_once()
    key = s3.upload_fileobj.await_args.kwargs["Key"]
    assert key != article.image_key
    s3.delete_object.assert_awaited_once_with(Bucket="test-images", Key=key)
    async with sessions() as session:
        saved = await session.get(ArticleModel, ARTICLE_ID)
    if change == "article-deleted":
        assert saved is None
    else:
        assert saved is not None
        assert saved.author_id == (
            OTHER_AUTHOR if change == "owner-changed" else article.author_id
        )
        assert saved.title == article.title
        assert saved.image_key == article.image_key
        assert saved.category_id == article.category_id


async def test_patch_replaces_the_image_current_at_lock_time(
    authenticated_client, article, sessions, s3, files
):
    intermediate_key = "articles/intermediate.png"

    async def concurrent_edit(**kwargs):
        async with sessions.begin() as session:
            await session.execute(
                update(ArticleModel)
                .where(ArticleModel.id == ARTICLE_ID)
                .values(title="Параллельная правка", image_key=intermediate_key)
            )

    s3.upload_fileobj.side_effect = concurrent_edit
    response = await authenticated_client.patch(PATH, files=files)

    s3.upload_fileobj.assert_awaited_once()
    key = s3.upload_fileobj.await_args.kwargs["Key"]
    saved = await assert_saved(
        sessions, article, title="Параллельная правка", image_key=key
    )
    assert_article_response(response, saved)
    s3.delete_object.assert_awaited_once_with(
        Bucket="test-images", Key=intermediate_key
    )
