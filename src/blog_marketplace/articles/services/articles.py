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
    ArticleUpdateSchema,
)
from blog_marketplace.articles.infrastructure.models import (
    ArticleModel,
    CategoryModel,
    DeletedArticleModel,
)
from blog_marketplace.articles.infrastructure.storage import ArticleStorage
from blog_marketplace.articles.services.categories import get_category_by_id
from blog_marketplace.articles.services.errors import (
    ArticleForbidden,
    ArticleNotFound,
    CategoryNotFound,
)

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


def _to_deleted_article(
    article: ArticleModel,
) -> DeletedArticleModel:
    result = DeletedArticleModel(
        id=article.id,
        title=article.title,
        description=article.description,
        text=article.text,
        category_id=article.category_id,
        author_id=article.author_id,
        image_key=article.image_key,
        created_at=article.created_at,
        updated_at=article.updated_at,
    )

    return result


def _check_constraint_category_fkey(e: IntegrityError) -> None:
    if (
        e.orig.sqlstate == "23503"
        and e.orig.diag.constraint_name == "articles_category_id_fkey"
    ):
        raise CategoryNotFound("Категория не найдена") from e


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

        _check_constraint_category_fkey(e)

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


async def update_article(
    article_id: UUID,
    author_id: UUID,
    data: ArticleUpdateSchema,
    session: AsyncSession,
    storage: ArticleStorage,
) -> ArticleResponse:
    old_image_key: str | None = None
    new_image_key: str | None = None
    commit_started = False
    stmt = (
        select(ArticleModel)
        .where(ArticleModel.id == article_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    try:
        if data.image is not None:
            async with session.begin():
                stmt_check = select(
                    ArticleModel.author_id,
                    ArticleModel.category_id,
                ).where(ArticleModel.id == article_id)
                result = await session.execute(stmt_check)
                row = result.one_or_none()
                if row is None:
                    raise ArticleNotFound("Статья не найдена")

                if row.author_id != author_id:
                    raise ArticleForbidden("Недостаточно прав на изменение")

                if data.category_id is not None and data.category_id != row.category_id:
                    category = await get_category_by_id(session, data.category_id)

                    if category is None:
                        raise CategoryNotFound("Категория не найдена")

            new_image_key = await storage.upload_image(data.image)

        async with session.begin():
            result = await session.execute(stmt)
            article = result.scalar_one_or_none()

            if article is None:
                raise ArticleNotFound("Статья не найдена")

            if article.author_id != author_id:
                raise ArticleForbidden("Недостаточно прав на изменение")

            update_data = data.model_dump(
                exclude_unset=True,
                exclude_none=True,
                include={"title", "description", "text", "category_id"},
            )

            if data.clear_description:
                update_data["description"] = None

            if "category_id" in update_data:
                new_category_id = update_data["category_id"]
                if new_category_id != article.category_id:
                    category = await session.get(
                        CategoryModel,
                        new_category_id,
                        populate_existing=True,
                    )
                    if category is None:
                        raise CategoryNotFound(
                            f"Категория {new_category_id} не найдена"
                        )

            for field, value in update_data.items():
                setattr(article, field, value)

            if new_image_key is not None:
                old_image_key = article.image_key
                article.image_key = new_image_key

            await session.flush()
            await session.refresh(article, attribute_names=["updated_at"])

            image_url = await storage.get_image_url(article.image_key)
            result = _to_article_response(article, image_url)

            commit_started = True
    except IntegrityError as e:
        if new_image_key is not None:
            await _cleanup_image(storage, new_image_key)

        _check_constraint_category_fkey(e)
        raise
    except (Exception, CancelledError):
        if new_image_key is not None:
            if commit_started is False:
                await _cleanup_image(storage, new_image_key)
            else:
                logger.exception(
                    "Неизвестен результат обновления статьи %s, old_key=%s, new_key=%s",
                    article_id,
                    old_image_key,
                    new_image_key,
                )
        raise

    if old_image_key is not None and old_image_key != new_image_key:
        await _cleanup_image(storage, old_image_key)

    return result


async def delete_article(
    article_id: UUID,
    author_id: UUID,
    session: AsyncSession,
) -> None:
    stmt = (
        select(ArticleModel)
        .where(ArticleModel.id == article_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    async with session.begin():
        result = await session.execute(stmt)
        article = result.scalar_one_or_none()
        if article is None:
            raise ArticleNotFound("Статья не найдена")
        if article.author_id != author_id:
            raise ArticleForbidden("Недостаточно прав")
        deleted_article = _to_deleted_article(article)
        session.add(deleted_article)
        await session.flush()
        await session.delete(article)
