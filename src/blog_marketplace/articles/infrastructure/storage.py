from asyncio import to_thread
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import UploadFile
from PIL import Image

from blog_marketplace.articles.services.errors import ImageTooLarge, InvalidImage

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

MAX_IMAGE_SIZE = 1024 * 1024 * 5
MAX_IMAGE_PIXELS = 16_000_000

IMAGE_TYPES = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}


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

        await self.internal.upload_fileobj(
            Fileobj=BytesIO(data),
            Bucket=self.bucket,
            Key=image_key,
            ExtraArgs={"ContentType": content_type},
        )

        return image_key

    async def get_image_url(self, image_key: str) -> str:
        return await self.public.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": self.bucket, "Key": image_key},
            ExpiresIn=900,
        )
