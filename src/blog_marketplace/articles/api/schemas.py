from datetime import datetime
from typing import Annotated, Any, Self
from uuid import UUID

from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


class CategoryCreateSchema(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CategoryResponse(BaseModel):
    id: UUID
    name: str


class ArticleCreateSchema(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True,
        str_min_length=1,
    )

    title: str
    description: str | None = None
    text: str
    category_id: UUID

    @model_validator(mode="before")
    @classmethod
    def check_null_bytes(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for field, value in data.items():
                if isinstance(value, str) and "\x00" in value:
                    raise ValueError(f"Поле {field} содержит недопустимый символ")
        return data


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


class ArticleListParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: UUID | None = None
    page_number: int = Field(default=1, ge=1)
    page_size: int = Field(default=9, ge=1, le=50)
    search: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True,
                min_length=1,
                max_length=200,
                pattern=r"^[^\x00]+$",
            ),
        ]
        | None
    ) = None


class ArticlePage(BaseModel):
    items: list[ArticleResponse]
    total: int = Field(ge=0)
    page_number: int = Field(ge=1)
    page_size: int = Field(ge=1)
    total_pages: int = Field(ge=0)


class ArticleUpdateSchema(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True,
        str_min_length=1,
        extra="forbid",
    )

    title: str | None = None
    description: str | None = None
    text: str | None = None
    category_id: UUID | None = None
    image: UploadFile | None = None
    clear_description: bool = False

    @model_validator(mode="before")
    @classmethod
    def check_null_bytes(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for field, value in data.items():
                if isinstance(value, str) and "\x00" in value:
                    raise ValueError(f"Поле {field} содержит недопустимый символ")
        return data

    @model_validator(mode="after")
    def check_request_body(self) -> Self:
        if self.clear_description and self.description is not None:
            raise ValueError("Нельзя менять описание и очищать одновременно")

        fields = (
            self.title,
            self.description,
            self.text,
            self.category_id,
            self.image,
        )

        if not self.clear_description and all(value is None for value in fields):
            raise ValueError("Запрос должен содержать хотя бы одно изменение")

        return self
