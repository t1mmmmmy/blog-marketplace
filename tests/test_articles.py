from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import delete, select

from blog_marketplace.articles.api.schemas import ArticleCreateSchema
from blog_marketplace.articles.infrastructure.models import ArticleModel, CategoryModel
from blog_marketplace.articles.services.errors import StorageUnavailable

pytestmark = pytest.mark.anyio


@pytest.fixture
def s3(client, monkeypatch):
    from blog_marketplace.app import app

    # Keep the real lifespan, storage dependency and public URL signer.
    internal = SimpleNamespace(upload_fileobj=AsyncMock(), delete_object=AsyncMock())
    monkeypatch.setattr(app.state.storage, "internal", internal)
    return internal


@pytest.fixture
async def form(sessions):
    category_id = uuid4()
    async with sessions.begin() as session:
        session.add(CategoryModel(id=category_id, name="Техника"))
    return {
        "title": "  Как выбрать ноутбук  ",
        "text": "  Сравните экраны.  ",
        "category_id": str(category_id),
    }


@pytest.fixture
def files():
    with Image.new("RGB", (4, 4)) as image, BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return {"image": ("photo.png", buffer.getvalue(), "image/png")}


async def assert_no_articles(sessions):
    async with sessions() as session:
        assert await session.scalar(select(ArticleModel.id)) is None


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({}, id="required-fields-only"),
        pytest.param({"description": "  Краткий обзор  "}, id="with-description"),
        pytest.param({"author_id": str(UUID(int=1))}, id="ignore-client-author"),
    ],
)
async def test_create_article(authenticated_client, sessions, s3, form, files, extra):
    client = authenticated_client
    me = await client.get("/me")
    assert me.status_code == 200
    response = await client.post("/articles", data=form | extra, files=files)

    assert response.status_code == 201
    body = response.json()
    async with sessions() as session:
        article = (await session.scalars(select(ArticleModel))).one()
    assert body["id"] == str(article.id)
    assert body["author_id"] == str(article.author_id) == me.json()["id"]
    assert body["category_id"] == str(article.category_id) == form["category_id"]
    assert body["title"] == article.title == form["title"].strip()
    assert body["text"] == article.text == form["text"].strip()
    description = extra.get("description")
    expected_description = description.strip() if description else None
    assert body["description"] == article.description == expected_description
    assert datetime.fromisoformat(body["created_at"]) == article.created_at
    assert datetime.fromisoformat(body["updated_at"]) == article.updated_at
    assert "image_key" not in body

    s3.upload_fileobj.assert_awaited_once()
    upload = s3.upload_fileobj.await_args.kwargs
    assert upload["Key"] == article.image_key
    assert upload["Fileobj"].read() == files["image"][1]
    url = urlsplit(body["image_url"])
    assert url.netloc == "images.example.org"
    assert url.path == f"/test-images/{article.image_key}"
    assert parse_qs(url.query)["X-Amz-Signature"][0]
    s3.delete_object.assert_not_called()


async def test_search_tracks_article_creation_and_edits(
    authenticated_client, sessions, s3, form, files
):
    client = authenticated_client
    created = await client.post("/articles", data=form, files=files)
    assert created.status_code == 201
    article_id = created.json()["id"]

    async def matching_ids(query):
        response = await client.get("/articles", params={"search": query})
        assert response.status_code == 200
        return [item["id"] for item in response.json()["items"]]

    assert await matching_ids("ноутбуки") == [article_id]
    assert await matching_ids("экраны") == [article_id]

    async with sessions.begin() as session:
        article = await session.get(ArticleModel, UUID(article_id))
        article.title = "Как выбрать кофемашину"
        article.description = "Сравнение капучинаторов"
        article.text = "Настройки помола"

    assert await matching_ids("ноутбук") == []
    assert await matching_ids("экраны") == []
    assert await matching_ids("кофемашина капучинатор помол") == [article_id]


async def test_create_article_requires_login(db_client, sessions, s3, form, files):
    response = await db_client.post("/articles", data=form, files=files)
    assert response.status_code == 401
    s3.upload_fileobj.assert_not_called()
    await assert_no_articles(sessions)


def test_null_byte_validator_handles_non_mapping_input():
    # The before-validator must let Pydantic report a malformed payload.
    with pytest.raises(ValidationError) as caught:
        ArticleCreateSchema.model_validate(["title", "text"])
    assert caught.value.errors()[0]["type"] == "model_type"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", "   "),
        ("text", " \t "),
        ("category_id", "not-a-uuid"),
        ("title", "a\x00b"),
        ("text", "a\x00b"),
        ("description", "a\x00b"),
    ],
)
async def test_invalid_article_form(
    authenticated_client, sessions, s3, form, files, field, value
):
    form[field] = value
    response = await authenticated_client.post("/articles", data=form, files=files)
    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert set(error) == {"loc", "msg", "type"}
    assert error["loc"][0] == "body"
    s3.upload_fileobj.assert_not_called()
    await assert_no_articles(sessions)


@pytest.mark.parametrize(
    ("image_size", "status"),
    [
        pytest.param(None, 422, id="missing"),
        pytest.param(10, 422, id="invalid"),
        pytest.param(5 * 1024 * 1024 + 1, 413, id="oversize"),
    ],
)
async def test_article_rejects_bad_image(
    authenticated_client, sessions, s3, form, image_size, status
):
    files = {}
    if image_size is not None:
        files["image"] = ("photo.png", b"x" * image_size, "image/png")
    response = await authenticated_client.post("/articles", data=form, files=files)
    assert response.status_code == status
    s3.upload_fileobj.assert_not_called()
    await assert_no_articles(sessions)


async def test_missing_category_skips_upload(
    authenticated_client, sessions, s3, form, files
):
    form["category_id"] = str(uuid4())
    response = await authenticated_client.post("/articles", data=form, files=files)
    assert response.status_code == 404
    s3.upload_fileobj.assert_not_called()
    await assert_no_articles(sessions)


@pytest.mark.parametrize("outage", ["offline", "overloaded"])
async def test_storage_unavailable_returns_503(
    authenticated_client, sessions, s3, form, files, outage
):
    if outage == "offline":
        failure = EndpointConnectionError(endpoint_url="http://private-minio:9000")
    else:
        failure = ClientError(
            {
                "Error": {"Code": "SlowDown", "Message": "private-minio"},
                "ResponseMetadata": {"HTTPStatusCode": 503},
            },
            "PutObject",
        )
    s3.upload_fileobj.side_effect = failure

    response = await authenticated_client.post("/articles", data=form, files=files)

    assert response.status_code == 503
    assert "временно недоступно" in response.json()["detail"]
    assert "private-minio" not in response.text
    s3.upload_fileobj.assert_awaited_once()
    s3.delete_object.assert_not_called()
    await assert_no_articles(sessions)


@pytest.mark.parametrize("delete_fails", [False, True])
async def test_category_disappears_during_upload(
    authenticated_client, sessions, s3, form, files, caplog, delete_fails
):
    async def remove_category(**kwargs):
        async with sessions.begin() as session:
            await session.execute(
                delete(CategoryModel).where(
                    CategoryModel.id == UUID(form["category_id"])
                )
            )

    s3.upload_fileobj.side_effect = remove_category
    if delete_fails:
        s3.delete_object.side_effect = EndpointConnectionError(
            endpoint_url="http://minio:9000"
        )

    response = await authenticated_client.post("/articles", data=form, files=files)

    assert response.status_code == 404
    assert response.json() == {"detail": "Категория не найдена"}
    s3.upload_fileobj.assert_awaited_once()
    key = s3.upload_fileobj.await_args.kwargs["Key"]
    s3.delete_object.assert_awaited_once_with(Bucket="test-images", Key=key)
    if delete_fails:
        assert any(
            key in record.getMessage()
            and record.exc_info
            and isinstance(record.exc_info[1], StorageUnavailable)
            for record in caplog.records
        )
    await assert_no_articles(sessions)
