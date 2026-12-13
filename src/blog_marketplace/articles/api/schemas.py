from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints


class CategoryCreateSchema(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CategoryResponse(BaseModel):
    id: UUID
    name: str


class ArticleCreateSchema(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, str_min_length=1)

    title: str
    description: str | None = None
    text: str
    category_id: UUID


class ArticleResponse(BaseModel):
    id: UUID
    title: str
    description: str | None
    text: str
    image_url: str
    category_id: UUID
    author_id: UUID
    created_at: datetime
    updated_at: datetime
