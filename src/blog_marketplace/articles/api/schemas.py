from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, StringConstraints


class CategoryCreateSchema(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CategoryResponse(BaseModel):
    id: UUID
    name: str
