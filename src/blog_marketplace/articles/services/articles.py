import logging
from asyncio import CancelledError
from uuid import UUID, uuid4

from anyio import fail_after
from fastapi import UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from blog_marketplace.articles.api.schemas import ArticleCreateSchema, ArticleResponse
from blog_marketplace.articles.infrastructure.models import ArticleModel
from blog_marketplace.articles.infrastructure.storage import ArticleStorage
from blog_marketplace.articles.services.categories import get_category_by_id
from blog_marketplace.articles.services.errors import CategoryNotFound

logger = logging.getLogger(__name__)


async def _cleanup_image(
    storage: ArticleStorage,
    image_key: str,
) -> None:
    try:
        with fail_after(3, shield=True):
            await storage.delete_image(image_key)
    except Exception:
        logger.exception(
            "Не удалось удалить изображение %s",
            image_key,
        )


async def create_article(
    data: ArticleCreateSchema,
    image: UploadFile,
    author_id: UUID,
    session: AsyncSession,
    storage: ArticleStorage,
) -> ArticleResponse:
    async with session.begin():
        category = await get_category_by_id(session, data.category_id)

        if category is None:
            raise CategoryNotFound("Категория не найдена")

    image_key = await storage.upload_image(image)
    commit_started = False
    try:
        image_url = await storage.get_image_url(image_key)

        article = ArticleModel(
            id=uuid4(),
            author_id=author_id,
            image_key=image_key,
            **data.model_dump(),
        )
        async with session.begin():
            session.add(article)
            await session.flush()
            result = ArticleResponse(
                id=article.id,
                author_id=article.author_id,
                image_url=image_url,
                created_at=article.created_at,
                updated_at=article.updated_at,
                **data.model_dump(),
            )

            commit_started = True
    except IntegrityError as e:
        await _cleanup_image(storage, image_key)

        if (
            e.orig.sqlstate == "23503"
            and e.orig.diag.constraint_name == "articles_category_id_fkey"
        ):
            raise CategoryNotFound("Категория не найдена") from e

        raise
    except (Exception, CancelledError):
        if commit_started:
            logger.exception(
                "Неизвестен результат транзакции. Необходимо проверить изображение %s",
                image_key,
            )
        else:
            await _cleanup_image(storage, image_key)
        raise

    return result
