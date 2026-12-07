from uuid import UUID

from fastapi import APIRouter, HTTPException

from blog_marketplace.articles.api.schemas import CategoryCreateSchema, CategoryResponse
from blog_marketplace.articles.services.categories import (
    create_category,
    get_categories,
    get_category_by_id,
)
from blog_marketplace.articles.services.errors import (
    CategoryConflict,
    DatabaseConnectionError,
)
from blog_marketplace.database import SessionDep

router = APIRouter()


@router.get("/categories", response_model=list[CategoryResponse])
async def categories(session: SessionDep):
    try:
        return await get_categories(session)
    except CategoryConflict as e:
        raise HTTPException(status_code=500, detail=str(e))
    except DatabaseConnectionError as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/categories", response_model=CategoryResponse, status_code=201)
async def create_new_category(data: CategoryCreateSchema, session: SessionDep):
    try:
        return await create_category(data, session)
    except CategoryConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except DatabaseConnectionError as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/categories/{category_id}", response_model=CategoryResponse)
async def get_category(category_id: UUID, session: SessionDep):
    result = await get_category_by_id(session, category_id)
    if result is None:
        raise HTTPException(status_code=404)
    return result
