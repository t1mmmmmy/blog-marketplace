from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Query, Request, Response, UploadFile

from blog_marketplace.articles.api.dependencies import StorageDep
from blog_marketplace.articles.api.schemas import (
    ArticleCreateSchema,
    ArticleListParams,
    ArticlePage,
    ArticleResponse,
    ArticleUpdateSchema,
    CategoryCreateSchema,
    CategoryResponse,
)
from blog_marketplace.articles.services.articles import (
    create_article,
    delete_article,
    get_articles,
    update_article,
)
from blog_marketplace.articles.services.categories import (
    create_category,
    get_categories,
    get_category_by_id,
)
from blog_marketplace.articles.services.errors import (
    ArticleForbidden,
    ArticleNotFound,
    CategoryConflict,
    CategoryNotFound,
    ImageTooLarge,
    InvalidImage,
)
from blog_marketplace.database import SessionDep

router = APIRouter()


@router.get("/categories", response_model=list[CategoryResponse])
async def categories(session: SessionDep):
    return await get_categories(session)


@router.post("/categories", response_model=CategoryResponse, status_code=201)
async def create_new_category(data: CategoryCreateSchema, session: SessionDep):
    try:
        return await create_category(data, session)
    except CategoryConflict as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.get("/categories/{category_id}", response_model=CategoryResponse)
async def get_category(category_id: UUID, session: SessionDep):
    result = await get_category_by_id(session, category_id)
    if result is None:
        raise HTTPException(status_code=404)
    return result


@router.post("/articles", response_model=ArticleResponse, status_code=201)
async def create_new_article(
    request: Request,
    data: Annotated[ArticleCreateSchema, Form()],
    image: UploadFile,
    session: SessionDep,
    storage: StorageDep,
):
    try:
        return await create_article(
            data=data,
            image=image,
            author_id=request.state.user_id,
            session=session,
            storage=storage,
        )
    except CategoryNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ImageTooLarge as e:
        raise HTTPException(status_code=413, detail=str(e)) from e
    except InvalidImage as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.get("/articles", response_model=ArticlePage)
async def get_articles_page(
    params: Annotated[ArticleListParams, Query()],
    session: SessionDep,
    storage: StorageDep,
):
    return await get_articles(params, session, storage)


@router.patch("/articles/{article_id}", response_model=ArticleResponse)
async def edit_article(
    article_id: UUID,
    request: Request,
    data: Annotated[
        ArticleUpdateSchema,
        Form(media_type="multipart/form-data"),
    ],
    session: SessionDep,
    storage: StorageDep,
) -> ArticleResponse:
    try:
        return await update_article(
            article_id=article_id,
            author_id=request.state.user_id,
            data=data,
            session=session,
            storage=storage,
        )
    except (ArticleNotFound, CategoryNotFound) as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ArticleForbidden as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    except ImageTooLarge as e:
        raise HTTPException(status_code=413, detail=str(e)) from e
    except InvalidImage as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.delete("/articles/{article_id}", status_code=204)
async def remove_article(
    article_id: UUID,
    request: Request,
    session: SessionDep,
) -> Response:
    try:
        await delete_article(
            article_id=article_id,
            author_id=request.state.user_id,
            session=session,
        )
    except ArticleNotFound as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ArticleForbidden as e:
        raise HTTPException(status_code=403, detail=str(e)) from e

    return Response(status_code=204)
