import logging
from asyncio import CancelledError
from uuid import UUID, uuid4

from anyio import fail_after
from fastapi import UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from blog_marketplace.articles.api.schemas import (
    ArticleCreateSchema,
    ArticleListParams,
    ArticlePage,
    ArticleResponse,
)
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


def _to_article_response(
    article: ArticleModel,
    image_url: str,
) -> ArticleResponse:
    result = ArticleResponse(
        id=article.id,
        title=article.title,
        description=article.description,
        text=article.text,
        image_url=image_url,
        category_id=article.category_id,
        author_id=article.author_id,
        created_at=article.created_at,
        updated_at=article.updated_at,
    )
    return result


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
            result = _to_article_response(article, image_url)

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


async def get_articles(
    params: ArticleListParams,
    session: AsyncSession,
    storage: ArticleStorage,
) -> ArticlePage:
    filters = []
    ordering = [
        ArticleModel.created_at.desc(),
        ArticleModel.id.desc(),
    ]

    if params.category_id is not None:
        filters.append(ArticleModel.category_id == params.category_id)
    if params.search is not None:
        query = func.websearch_to_tsquery(
            "russian",
            params.search,
        )
        filters.append(ArticleModel.search_vector.bool_op("@@")(query))
        rank = func.ts_rank_cd(
            ArticleModel.search_vector,
            query,
        )
        ordering.insert(0, rank.desc())

    async with session.begin():
        count_stmt = select(func.count()).select_from(ArticleModel).where(*filters)
        total = (await session.execute(count_stmt)).scalar_one()
        offset = (params.page_number - 1) * params.page_size
        total_pages = (total + params.page_size - 1) // params.page_size
        if offset < total:
            stmt = (
                select(ArticleModel)
                .where(*filters)
                .order_by(*ordering)
                .offset(offset)
                .limit(params.page_size)
            )
            result = await session.scalars(stmt)
            articles = result.all()
        else:
            articles = []
    items = []
    for article in articles:
        image_url = await storage.get_image_url(article.image_key)
        items.append(_to_article_response(article, image_url))
    return ArticlePage(
        items=items,
        total=total,
        page_number=params.page_number,
        page_size=params.page_size,
        total_pages=total_pages,
    )
