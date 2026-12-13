from typing import Annotated

from fastapi import Depends, Request

from blog_marketplace.articles.infrastructure.storage import ArticleStorage


async def get_storage(request: Request) -> ArticleStorage:
    return request.app.state.storage


StorageDep = Annotated[ArticleStorage, Depends(get_storage)]
