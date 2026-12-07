from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from blog_marketplace.articles.api.schemas import CategoryCreateSchema, CategoryResponse
from blog_marketplace.articles.infrastructure.models import CategoryModel
from blog_marketplace.articles.services.errors import (
    CategoryConflict,
    DatabaseConnectionError,
)


async def create_category(data: CategoryCreateSchema, session: AsyncSession):
    category_id = uuid4()
    try:
        async with session.begin():
            session.add(
                CategoryModel(
                    id=category_id,
                    name=data.name,
                )
            )
    except IntegrityError as e:
        if e.orig.diag.constraint_name == "ix_categories_lower_name":
            raise CategoryConflict("Ошибка при создании категории") from e
        raise DatabaseConnectionError(
            "Ошибка соединения, повторите попытку позже"
        ) from e

    return CategoryResponse(
        id=category_id,
        name=data.name,
    )


async def get_categories(session: AsyncSession):
    try:
        result = await session.scalars(
            select(CategoryModel).order_by(CategoryModel.name, CategoryModel.id)
        )
        return list(result.all())
    except IntegrityError as e:
        raise DatabaseConnectionError(
            "Ошибка соединения, повторите попытку позже"
        ) from e


async def get_category_by_id(session: AsyncSession, category_id: UUID):
    result = await session.execute(
        select(CategoryModel).where(CategoryModel.id == category_id)
    )
    return result.scalars().first()
