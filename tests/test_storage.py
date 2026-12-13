import re
from io import BytesIO
from unittest.mock import ANY, AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from fastapi import Request, UploadFile
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from starlette.datastructures import Headers

from blog_marketplace.articles.api.dependencies import get_storage
from blog_marketplace.articles.infrastructure.storage import ArticleStorage
from blog_marketplace.articles.services.errors import (
    ImageTooLarge,
    InvalidImage,
    StorageUnavailable,
)

pytestmark = pytest.mark.anyio
FIVE_MIB = 5 * 1024 * 1024


@pytest.fixture
def storage():
    return ArticleStorage(
        internal=AsyncMock(), public=AsyncMock(), bucket="test-article-images"
    )


def image_bytes(fmt, size=(64, 64), **options):
    with Image.new("L", size, 127) as image, BytesIO() as buffer:
        image.save(buffer, format=fmt, **options)
        return buffer.getvalue()


def truncated_png():
    # Keep a readable header but discard the pixel data needed by image.load().
    data = image_bytes("PNG")
    return data[: data.index(b"IDAT") + 4]


def upload(data):
    # The client-supplied filename and MIME type are deliberately misleading.
    return UploadFile(
        file=BytesIO(data),
        filename="photo.jpg",
        headers=Headers({"content-type": "image/jpeg"}),
    )


@pytest.mark.parametrize(
    ("fmt", "extension", "mime"),
    [
        ("JPEG", "jpg", "image/jpeg"),
        ("PNG", "png", "image/png"),
        ("WEBP", "webp", "image/webp"),
    ],
)
async def test_upload_uses_actual_image_format(storage, fmt, extension, mime):
    data = image_bytes(fmt)
    file = upload(data)
    await file.read(8)

    key = await storage.upload_image(file)

    assert re.fullmatch(rf"articles/[0-9a-f]{{32}}\.{extension}", key)
    send = storage.internal.upload_fileobj
    send.assert_awaited_once_with(
        Fileobj=ANY,
        Bucket=storage.bucket,
        Key=key,
        ExtraArgs={"ContentType": mime},
    )
    assert send.await_args.kwargs["Fileobj"].read() == data
    storage.public.upload_fileobj.assert_not_called()


async def test_repeated_upload_gets_a_new_key(storage):
    data = image_bytes("PNG")
    first = await storage.upload_image(upload(data))
    second = await storage.upload_image(upload(data))
    assert first != second
    assert storage.internal.upload_fileobj.await_count == 2


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"plain text", id="fake-jpeg"),
        pytest.param(image_bytes("GIF"), id="unsupported-gif"),
        pytest.param(truncated_png(), id="truncated-png"),
    ],
)
async def test_invalid_images_never_reach_storage(storage, data):
    with pytest.raises(InvalidImage):
        await storage.upload_image(upload(data))
    storage.internal.upload_fileobj.assert_not_called()


async def test_image_size_limit_is_inclusive(storage):
    # PNG text metadata lets us hit the byte limit without changing pixel count.
    def png_with_comment(length):
        info = PngInfo()
        info.add_text("Comment", "x" * length)
        return image_bytes("PNG", pnginfo=info)

    comment_length = FIVE_MIB - len(png_with_comment(0))
    data = png_with_comment(comment_length)
    assert len(data) == FIVE_MIB
    await storage.upload_image(upload(data))
    storage.internal.upload_fileobj.assert_awaited_once()

    with pytest.raises(ImageTooLarge):
        await storage.upload_image(upload(png_with_comment(comment_length + 1)))
    assert storage.internal.upload_fileobj.call_count == 1


async def test_upload_stops_reading_after_one_extra_byte(storage):
    file = upload(b"x" * (FIVE_MIB + 1024))
    with pytest.raises(ImageTooLarge):
        await storage.upload_image(file)
    assert file.file.tell() == FIVE_MIB + 1
    storage.internal.upload_fileobj.assert_not_called()


async def test_pixel_limit_is_inclusive(storage):
    await storage.upload_image(upload(image_bytes("PNG", (4000, 4000))))
    storage.internal.upload_fileobj.assert_awaited_once()

    with pytest.raises(ImageTooLarge):
        await storage.upload_image(upload(image_bytes("PNG", (4001, 4000))))
    assert storage.internal.upload_fileobj.call_count == 1


async def test_pillow_decompression_bomb_is_too_large(storage, monkeypatch):
    data = image_bytes("PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(ImageTooLarge) as failure:
        await storage.upload_image(upload(data))
    assert isinstance(failure.value.__cause__, Image.DecompressionBombError)
    storage.internal.upload_fileobj.assert_not_called()


@pytest.mark.parametrize(
    "error_type",
    [
        EndpointConnectionError,
        ConnectTimeoutError,
        ReadTimeoutError,
        ConnectionClosedError,
    ],
)
async def test_upload_translates_connection_failures(storage, error_type):
    failure = error_type(endpoint_url="http://minio:9000")
    storage.internal.upload_fileobj.side_effect = failure

    with pytest.raises(StorageUnavailable) as caught:
        await storage.upload_image(upload(image_bytes("PNG")))

    assert caught.value.__cause__ is failure


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
async def test_delete_translates_temporary_s3_errors(storage, status):
    failure = ClientError(
        {"ResponseMetadata": {"HTTPStatusCode": status}}, "DeleteObject"
    )
    storage.internal.delete_object.side_effect = failure

    with pytest.raises(StorageUnavailable) as caught:
        await storage.delete_image("articles/photo.png")

    assert caught.value.__cause__ is failure
    storage.internal.delete_object.assert_awaited_once_with(
        Bucket=storage.bucket, Key="articles/photo.png"
    )


@pytest.mark.parametrize(
    ("status", "code"),
    [(400, "InvalidRequest"), (403, "AccessDenied"), (404, "NoSuchBucket")],
)
async def test_permanent_s3_errors_keep_the_original_exception(storage, status, code):
    failure = ClientError(
        {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
        "PutObject",
    )
    storage.internal.upload_fileobj.side_effect = failure

    with pytest.raises(ClientError) as caught:
        await storage.upload_image(upload(image_bytes("JPEG")))

    assert caught.value is failure


async def test_upload_propagates_unrelated_errors(storage):
    storage.internal.upload_fileobj.side_effect = ConnectionError("S3 unavailable")
    with pytest.raises(ConnectionError, match="S3 unavailable"):
        await storage.upload_image(upload(image_bytes("JPEG")))


async def test_image_url_is_signed_for_the_public_endpoint(monkeypatch):
    from blog_marketplace.app import app

    monkeypatch.setenv("S3_ENDPOINT", "http://minio:9000")
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT", "https://images.example.org")
    monkeypatch.setenv("S3_BUCKET", "test-images")
    async with app.router.lifespan_context(app):
        storage = await get_storage(Request({"type": "http", "app": app}))
        url = urlsplit(await storage.get_image_url("articles/photo.png"))

    assert url.scheme == "https"
    assert url.netloc == "images.example.org"
    assert url.path == "/test-images/articles/photo.png"
    query = parse_qs(url.query)
    assert query["X-Amz-Expires"] == ["900"]
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert query["X-Amz-Signature"][0]
