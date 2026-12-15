import logging
from asyncio import CancelledError, to_thread
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING
from uuid import uuid4

from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from fastapi import UploadFile
from PIL import Image

from blog_marketplace.articles.services.errors import (
    ImageTooLarge,
    InvalidImage,
    StorageUnavailable,
)

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

logger = logging.getLogger(__name__)

MAX_IMAGE_SIZE = 1024 * 1024 * 5
MAX_IMAGE_PIXELS = 16_000_000

IMAGE_TYPES = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}


@contextmanager
def _handle_storage_errors():
    try:
        yield
    except (
        EndpointConnectionError,
        ConnectionClosedError,
        ReadTimeoutError,
        ConnectTimeoutError,
    ) as e:
        raise StorageUnavailable("Хранилище изображений временно недоступно") from e
    except ClientError as e:
        status_code = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")

        if status_code in {429, 500, 502, 503, 504}:
            raise StorageUnavailable("Хранилище временно недоступно") from e

        raise


@dataclass
class ArticleStorage:
    internal: "S3Client"
    public: "S3Client"
    bucket: str

    @staticmethod
    def _validate_image(data: bytes) -> tuple[str, str]:
        try:
            with Image.open(BytesIO(data), formats=list(IMAGE_TYPES)) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise ImageTooLarge("Слишком большое разрешение")

                image.load()

                return IMAGE_TYPES[image.format]
        except Image.DecompressionBombError as e:
            raise ImageTooLarge("Слишком большое разрешение") from e
        except (OSError, ValueError, SyntaxError) as e:
            raise InvalidImage("Некорректное изображение") from e

    async def upload_image(self, file: UploadFile) -> str:
        await file.seek(0)
        data = await file.read(MAX_IMAGE_SIZE + 1)

        if len(data) > MAX_IMAGE_SIZE:
            raise ImageTooLarge("Изображение превышает 5 МБ")

        extension, content_type = await to_thread(self._validate_image, data)

        image_key = f"articles/{uuid4().hex}.{extension}"

        try:
            with _handle_storage_errors():
                await self.internal.upload_fileobj(
                    Fileobj=BytesIO(data),
                    Bucket=self.bucket,
                    Key=image_key,
                    ExtraArgs={"ContentType": content_type},
                )
        except (StorageUnavailable, CancelledError):
            logger.exception(
                "Неизвестен результат загрузки изображения %s",
                image_key,
            )
            raise

        return image_key

    async def get_image_url(self, image_key: str) -> str:
        return await self.public.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": self.bucket, "Key": image_key},
            ExpiresIn=900,
        )

    async def delete_image(self, image_key: str) -> None:
        with _handle_storage_errors():
            await self.internal.delete_object(Bucket=self.bucket, Key=image_key)
